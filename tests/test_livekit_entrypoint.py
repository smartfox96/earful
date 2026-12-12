"""LiveKit entrypoint integration tests: VirtualJobContext, deterministic entropy,
provider & turn-detector substitution, dynamic tool witnessing, and RealtimeModel refusal."""

from __future__ import annotations

import asyncio
import datetime
import importlib.util
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit.agents import llm

from earful.core.checker import PASS
from earful.livekit import (
    Case,
    ContextPolicy,
    ScriptedModel,
    UserSpeech,
    run_case,
    tool_failed,
    tool_returned,
    user_said,
)


@dataclass
class _OrderState:
    orders: list[str] = field(default_factory=list)


class _DummyTurnDetector:
    """Mimics MultilingualModel / EnglishModel / inference.TurnDetector."""

    @property
    def model(self) -> str:
        return "multilingual-eou"

    @property
    def provider(self) -> str:
        return "livekit"

    async def unlikely_threshold(self, language: Any = None) -> float | None:
        return 0.5

    async def supports_language(self, language: Any = None) -> bool:
        return True

    async def predict_end_of_turn(self, chat_ctx: Any, *, timeout: float | None = None) -> float:
        raise AssertionError(
            "real turn detector should have been substituted by ScriptedTurnDetector"
        )


class _FakeRealtime(llm.RealtimeModel):
    def __init__(self) -> None:
        pass

    def session(self, *_args: Any, **_kwargs: Any) -> Any:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


def test_static_ast_analyzer_is_deleted():
    assert importlib.util.find_spec("earful.livekit.application") is None


def test_starter_entrypoint_substitutes_providers_and_turn_detector_and_greets():
    """Starter shape: @server.rtc_session(), Agent(llm=...), turn_detection=..., greeting."""
    server = lk.AgentServer()

    class StarterAssistant(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are a helpful host.", llm="openai/gpt-4o-mini")

    @server.rtc_session()
    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(
            stt="deepgram/nova-3",
            llm="openai/gpt-4o",
            tts="cartesia/sonic-2",
            turn_detection=_DummyTurnDetector(),
        )
        await session.start(agent=StarterAssistant(), room=ctx.room)
        await session.generate_reply(instructions="Greet the caller warmly.")

    case = Case(
        name="starter_shape",
        entrypoint=entrypoint,
        speeches=[UserSpeech(start=3.0, end=4.0, transcript="Hello there.")],
        policy=ScriptedModel()
        .when(user_said("Hello"), say="Nice to hear from you.")
        .otherwise(say="Welcome to Earful."),
    )
    result = run_case(case)
    assert result.report.valid
    assert result.report.outcome("L1") == PASS
    assert result.report.outcome("M1") == PASS
    assert result.report.outcome("M2") == PASS
    substituted = result.events[0]["data"]["scenario"]["substituted"]
    assert "llm" in substituted
    assert "stt" in substituted
    assert "tts" in substituted
    assert "turn_detection" in substituted
    assert "_DummyTurnDetector" in substituted["turn_detection"]
    assert "StarterAssistant.llm" in substituted
    assert "substituted providers" in result.report.session_scope


class _ExecutorTurnDetector(_DummyTurnDetector):
    """Holds the job's inference executor from its constructor, as LiveKit's plugin does."""

    def __init__(self, inference_executor: Any = None) -> None:
        self._executor = inference_executor or lk.get_job_context().inference_executor


def _turn_detector_case(build: Any, *, on_agent: bool = False) -> Case:
    async def entrypoint(ctx: lk.JobContext) -> None:
        detector = build()
        session: lk.AgentSession[Any] = lk.AgentSession(
            llm="openai/gpt-4o-mini", **({} if on_agent else {"turn_detection": detector})
        )
        agent = lk.Agent(
            instructions="You host a bistro.", **({"turn_detection": detector} if on_agent else {})
        )
        await session.start(agent=agent, room=ctx.room)

    return Case(
        name="built_turn_detector",
        entrypoint=entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Hello there.")],
        policy=ScriptedModel().otherwise(say="Welcome to the bistro."),
    )


@pytest.mark.parametrize("on_agent", [False, True])
def test_a_turn_detector_holding_the_inference_executor_is_substituted(on_agent):
    result = run_case(_turn_detector_case(_ExecutorTurnDetector, on_agent=on_agent))
    assert result.report.valid
    assert result.report.outcome("L1") == PASS
    assert result.report.outcome("M2") == PASS
    substituted = result.events[0]["data"]["scenario"]["substituted"]
    key = "Agent.turn_detection" if on_agent else "turn_detection"
    assert "_ExecutorTurnDetector" in substituted[key]
    assert "substituted providers" in result.report.session_scope


def test_running_a_model_through_the_inference_executor_makes_the_run_invalid():
    class Host(lk.Agent):
        @lk.function_tool
        async def classify(self) -> str:
            """Classify the caller's request with a local model."""
            executor = lk.get_job_context().inference_executor
            found = await executor.do_inference("intent_classifier", b"{}")
            return found.decode() if found else ""

    async def entrypoint(ctx: lk.JobContext) -> None:
        session: lk.AgentSession[Any] = lk.AgentSession(llm="openai/gpt-4o-mini")
        await session.start(agent=Host(instructions="You host a bistro."), room=ctx.room)

    case = Case(
        name="local_inference",
        entrypoint=entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Hello there.")],
        policy=ScriptedModel()
        .when(tool_failed("classify"), say="Sorry.")
        .otherwise(call="classify"),
    )
    result = run_case(case, require_valid=False)
    assert not result.report.valid
    assert result.invalid == [
        "harness error: InferenceExecutor.do_inference('intent_classifier') is not modelled"
    ]


def test_the_turn_detector_plugin_is_built_without_its_downloaded_languages(monkeypatch):
    import sys
    import types

    class EOUModelBase(_DummyTurnDetector):
        def __init__(
            self,
            model_type: str = "en",
            inference_executor: Any = None,
            unlikely_threshold: float | None = None,
            load_languages: bool = True,
        ) -> None:
            self._executor = inference_executor or lk.get_job_context().inference_executor
            if load_languages:
                raise RuntimeError('Could not find file "languages.json".')

    class MultilingualModel(EOUModelBase):
        def __init__(self) -> None:
            super().__init__(model_type="multilingual")

    plugin = types.ModuleType("livekit.plugins.turn_detector.base")
    monkeypatch.setattr(plugin, "EOUModelBase", EOUModelBase, raising=False)
    monkeypatch.setitem(sys.modules, "livekit.plugins.turn_detector.base", plugin)
    init = EOUModelBase.__init__

    result = run_case(_turn_detector_case(MultilingualModel))
    assert result.report.valid and result.report.outcome("M2") == PASS
    substituted = result.events[0]["data"]["scenario"]["substituted"]
    assert "MultilingualModel" in substituted["turn_detection"]
    assert EOUModelBase.__init__ is init


def test_the_livekit_inference_turn_detector_built_in_the_entrypoint_is_substituted():
    from livekit.agents import inference

    if not hasattr(inference, "TurnDetector"):
        pytest.skip(f"livekit-agents {lk.__version__} has no inference.TurnDetector")
    result = run_case(_turn_detector_case(inference.TurnDetector))
    assert result.report.valid and result.report.outcome("M2") == PASS
    substituted = result.events[0]["data"]["scenario"]["substituted"]
    assert substituted["turn_detection"].startswith("livekit.agents.inference.")


def test_outbound_sip_entrypoint_uses_job_context_tool_wait_and_deletes_room():
    """Outbound/SIP: get_job_context(), participant.identity, 3s tool_wait_us, delete_room."""
    observed: dict[str, Any] = {}

    class OutboundAgent(lk.Agent):
        def __init__(self, caller_id: str) -> None:
            super().__init__(instructions=f"Outbound call to {caller_id}.")
            self._caller_id = caller_id

        @lk.function_tool
        async def lookup_account(self) -> str:
            """Look up the caller's account (takes 3s)."""
            job_ctx = lk.get_job_context()
            observed["tool_room"] = job_ctx.room.name
            await asyncio.sleep(3.0)
            return f"account:{self._caller_id}:active"

        @lk.function_tool
        async def hangup_call(self) -> None:
            """Disconnect and delete the room."""
            job_ctx = lk.get_job_context()
            await job_ctx.api.room.delete_room(type("Req", (), {"room": job_ctx.room.name})())

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        participant = await ctx.wait_for_participant()
        observed["identity"] = participant.identity
        observed["tier"] = participant.attributes.get("tier")
        observed["job_meta"] = ctx.job.metadata
        session: lk.AgentSession[Any] = lk.AgentSession(llm="openai/gpt-4o-mini")
        await session.start(agent=OutboundAgent(participant.identity), room=ctx.room)

    case = Case(
        name="outbound_sip",
        entrypoint=entrypoint,
        room_name="sip-call-42",
        job_metadata='{"campaign": "renewal"}',
        participant_identity="sip_+15551234567",
        participant_attributes={"tier": "gold"},
        speeches=[
            UserSpeech(start=0.5, end=1.5, transcript="Check my account."),
            UserSpeech(start=8.0, end=9.0, transcript="Thanks, goodbye."),
        ],
        policy=ScriptedModel()
        .when(user_said("goodbye"), say="Goodbye.", call="hangup_call")
        .when(tool_returned("lookup_account"), say="Your account is active.")
        .otherwise(call="lookup_account"),
        contracts={"L1": {"tool_wait_us": {"lookup_account": 3_500_000}}},
    )
    result = run_case(case)
    assert result.report.valid
    assert result.report.outcome("L1") == PASS
    assert result.report.outcome("M2") == PASS
    assert observed == {
        "identity": "sip_+15551234567",
        "tier": "gold",
        "job_meta": '{"campaign": "renewal"}',
        "tool_room": "sip-call-42",
    }
    assert any(
        e["kind"] == "fw.room_deleted" and e["data"]["room"] == "sip-call-42" for e in result.events
    )


def test_stateful_userdata_and_deterministic_entropy_yield_identical_hashes():
    """Shape 3: userdata + uuid4/secrets.choice/token_hex/datetime.now are 100% deterministic."""
    import os

    def make_case(perturb_urandom: bool = False) -> Case:
        class OrderAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(instructions="Take orders.")

            @lk.function_tool
            async def create_order(self, context: lk.RunContext[_OrderState], item: str) -> str:
                """Create a deterministic order id."""
                if perturb_urandom:
                    os.urandom(32)
                code = secrets.choice(["ALPHA", "BETA", "GAMMA"])
                token = secrets.token_hex(4)
                order_uuid = str(uuid.uuid4())
                stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
                order_id = f"{code}-{token}-{order_uuid[:8]}@{stamp}"
                context.userdata.orders.append(order_id)
                return order_id

        async def entrypoint(ctx: lk.JobContext) -> None:
            await ctx.connect()
            session = lk.AgentSession[_OrderState](userdata=_OrderState(), llm="openai/gpt-4o-mini")
            await session.start(agent=OrderAgent(), room=ctx.room)

        return Case(
            name="deterministic_orders",
            entrypoint=entrypoint,
            speeches=[UserSpeech(start=0.5, end=1.5, transcript="Order a latte.")],
            policy=ScriptedModel()
            .when(tool_returned("create_order"), say="Your order is placed.")
            .otherwise(call=("create_order", {"item": "latte"})),
        )

    r1 = run_case(make_case(), seed=42)
    r2 = run_case(make_case(perturb_urandom=True), seed=42)
    r3 = run_case(make_case(), seed=99)
    assert r1.report.valid and r2.report.valid and r3.report.valid
    assert r1.hash == r2.hash
    out1 = next(e["data"]["output"] for e in r1.events if e["kind"] == "tool.returned")
    out2 = next(e["data"]["output"] for e in r2.events if e["kind"] == "tool.returned")
    out3 = next(e["data"]["output"] for e in r3.events if e["kind"] == "tool.returned")
    assert out1 == out2
    assert out1 != out3


def test_multi_agent_handoff_session_events_and_dynamic_update_tools():
    """Shape 4: multi-agent handoff, session.on wired in entrypoint, dynamic update_tools."""
    states_seen: list[str] = []

    class BillingAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You handle billing.", llm="openai/gpt-4o")

        @lk.function_tool
        async def check_invoice(self) -> str:
            """Check latest invoice."""
            return "invoice-paid"

    class Receptionist(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You greet and route callers.")

        @lk.function_tool
        async def to_billing(self) -> tuple[lk.Agent, str]:
            """Hand off to billing."""
            return BillingAgent(), "Transferring to billing."

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(llm="openai/gpt-4o-mini")

        @session.on("agent_state_changed")
        def _on_state(ev: Any) -> None:
            states_seen.append(str(ev.new_state))

        await session.start(agent=Receptionist(), room=ctx.room)

    case = Case(
        name="handoff_entrypoint",
        entrypoint=entrypoint,
        speeches=[
            UserSpeech(start=0.5, end=1.5, transcript="Transfer me to billing."),
            UserSpeech(start=5.5, end=6.5, transcript="Check my invoice."),
        ],
        policy=ScriptedModel()
        .when(tool_returned("check_invoice"), say="Your invoice is paid.")
        .when(user_said("invoice"), call="check_invoice")
        .when(tool_returned("to_billing"), say="Billing speaking, how can I help?")
        .otherwise(call="to_billing"),
        context_policy=ContextPolicy(handoff="fresh_allowed"),
    )
    result = run_case(case)
    assert result.report.valid
    assert result.report.outcome("L1") == PASS
    assert result.report.outcome("M2") == PASS
    assert states_seen  # session.on wired inside entrypoint fired!
    tool_names = [e["data"]["name"] for e in result.events if e["kind"] == "tool.called"]
    assert tool_names == ["to_billing", "check_invoice"]


def test_realtime_model_in_entrypoint_is_substituted_and_run():
    async def realtime_entry(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(llm=_FakeRealtime())
        await session.start(agent=lk.Agent(instructions="hi"), room=ctx.room)

    case = Case(
        name="realtime_substituted",
        entrypoint=realtime_entry,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Hi.")],
        policy=ScriptedModel().otherwise(say="Hello."),
    )
    result = run_case(case)
    assert result.report.valid
    assert result.report.outcome("L1") == PASS
    assert "_FakeRealtime" in result.events[0]["data"]["scenario"]["substituted"]["realtime_model"]


def _http_retry_case(key):
    import aiohttp

    from earful.scripted.http import HttpRoute

    class Host(lk.Agent):
        @llm.function_tool
        async def book(self) -> str:
            """Book a table for four."""
            async with aiohttp.ClientSession(
                base_url="https://bistro.example",
                headers={} if key is None else {"Idempotency-Key": key},
            ) as client:
                for _ in range(2):
                    try:
                        async with client.post("/book", json={"party": 4}) as response:
                            return (
                                "Try again later"
                                if response.status >= 500
                                else (await response.json())["receipt"]
                            )
                    except (aiohttp.ServerTimeoutError, aiohttp.ServerDisconnectedError):
                        continue
            return "Try again later"

    async def entrypoint(ctx: lk.JobContext) -> None:
        async with aiohttp.ClientSession() as client:
            try:
                response = await client.get("https://bistro.example/config")
            except aiohttp.ClientError:
                pass  # the fixture has a usable local configuration
            else:
                assert await response.json() == {"open": True}
        session: lk.AgentSession[Any] = lk.AgentSession(llm="openai/gpt-4o-mini")
        await session.start(Host(instructions="Book tables."), room=ctx.room)

    return Case(
        name="http-booking",
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Book a table for four.")],
        policy=(
            ScriptedModel()
            .when(tool_returned("book"), say="Thank you.")
            .otherwise(call=("book", {}))
        ),
        http=[
            HttpRoute("GET", "/config", latency=0.1, response={"open": True}),
            HttpRoute("POST", "/book", intent="booking", tools=("book",)),
        ],
        backend_mode="keyed",
    )


@pytest.mark.parametrize("key", [None, "party-4"])
def test_http_routes_judge_unmodified_booking_retries(key):
    from earful.livekit import explore

    case = _http_retry_case(key)
    baseline = run_case(case)
    assert [e["kind"] for e in baseline.events[:2]] == ["run.start", "http.requested"]
    assert baseline.events[0]["data"]["scenario"]["intents"] == [
        {"intent": "booking", "tools": ["book"], "authorized": 1}
    ]
    found = explore(case, variables=(), fault_profile="all", workers=0)
    assert any("http.connection_reset 2" in t.candidate.base for t in found.tried)
    assert ("A2/rule" in {str(p) for p in found.predicates()}) == (key is None)
    assert not found.errored


def test_recording_replays_offered_tools_and_judges_an_optimistic_reply(tmp_path):
    from dataclasses import replace

    from earful.livekit import explore, record
    from earful.scripted.cassette import RecordedModel
    from earful.scripted.model import Reply, ToolCall
    from earful.scripted.parties.model import offered_tools
    from earful.scripted.playbook import Context

    case = _http_retry_case("party-4")
    case.http[1] = replace(case.http[1], latency=3.0)

    def complete(items):
        schemas = offered_tools.get()
        assert [one["function"]["name"] for one in schemas] == ["book"]
        if Context.of(items).tool_results:
            return Reply("Thank you.")
        return Reply("Wonderful, I booked your table.", (ToolCall("book", "{}"),))

    path = record(
        case,
        tmp_path / "booking.json",
        completer=complete,
        claims={"booking": ("booked your table",)},
    )
    fallback = case.policy
    case.policy = RecordedModel(path, fallback=fallback)
    first = explore(case, workers=0, variables=(), faults=("backend.drop",))
    second = explore(case, workers=0, variables=(), faults=("backend.drop",))
    assert any(str(predicate) == "A3/rule" for predicate in first.predicates())
    assert [t.outcome.hash for t in first.tried] == [t.outcome.hash for t in second.tried]
    assert not first.errored


def test_setup_connection_reset_is_buffered_after_run_start():
    from earful.livekit import Fault

    case = _http_retry_case("party-4")
    case.faults = [Fault("http.connection_reset", 1, 0.05)]
    result = run_case(case)
    start, request, injection = result.events[:3]
    assert [e["seq"] for e in (start, request, injection)] == [0, 1, 2]
    assert [e["kind"] for e in (start, request, injection)] == [
        "run.start",
        "http.requested",
        "provider.fault_injected",
    ]
    assert request["data"]["method"] == "GET" and request["data"]["request"] == 1
    assert injection["data"] == {"of": "http.connection_reset", "nth": 1, "us": 50_000}
    assert not result.events[-1]["data"].get("unapplied")


def test_entrypoint_intent_names_unknown_tool():
    from shapes.livekit.entrypoint_intent_names_unknown_tool import case

    with pytest.raises(ValueError, match="intents name unknown tools.*cretae_booking"):
        run_case(case())


def _sync_prewarm(proc):
    assert lk.get_job_context().proc is proc
    assert proc.pid == 1
    proc.userdata["worker"] = "ready"


async def _async_prewarm(proc):
    await asyncio.sleep(0)
    _sync_prewarm(proc)


@pytest.mark.parametrize(
    "prewarm",
    [_sync_prewarm, _async_prewarm, f"{__name__}:_sync_prewarm", f"{__name__}:_async_prewarm"],
)
def test_prewarm_populates_userdata_before_entrypoint(prewarm):
    async def start(ctx):
        assert ctx.is_fake_job() and ctx.proc.userdata == {"worker": "ready"}
        local = ctx.room.local_participant
        first = await local.publish_track(type("Track", (), {"name": "music"})())
        second = await local.publish_track(object())
        assert first.sid == "TR_1" and first.name == "music" and first.track.name == "music"
        await local.unpublish_track(first.sid)
        third = await local.publish_track(object())
        assert set(local.track_publications) == {second.sid, third.sid} and second.sid != third.sid

        @local.register_rpc_method("greet")
        async def greet(data):
            return f"{data.caller_identity}/{data.payload}"

        assert await local.invoke_rpc("greet", "hello") == "caller/hello"
        local.register_rpc_method("direct", lambda data: data.request_id)
        assert await local.invoke_rpc("direct", request_id="other") == "other"
        await lk.AgentSession().start(agent=lk.Agent(instructions="Welcome."), room=ctx.room)

    assert run_case(
        Case("host", entrypoint=start, prewarm=prewarm, policy=ScriptedModel())
    ).report.valid


def test_prewarm_requires_entrypoint_and_callable():
    with pytest.raises(ValueError, match=r"prewarm requires Case\(entrypoint="):
        Case("host", prewarm=_sync_prewarm).check()
    with pytest.raises(ValueError, match="prewarm must be a function or module:function"):
        Case("host", entrypoint=_async_prewarm, prewarm=8).check()


def test_agent_owned_realtime_booking_uses_the_scripted_server():
    from shapes.livekit.agent_owned_realtime import case

    result = run_case(case())
    assert result.report.valid and result.report.outcome("A2") == PASS
    assert result.report.outcome("L1") == PASS
    assert (
        "BookingAgentWithRealtimeModel.realtime_model"
        in result.events[0]["data"]["scenario"]["substituted"]
    )


@pytest.mark.parametrize(
    "pattern,valid",
    [
        ("RuntimeError", True),
        ("entrypoint:RuntimeError", True),
        ("cleanup failed", True),
        ("LookupError", False),
    ],
)
def test_allowed_application_errors_still_appear_in_the_ledger_and_report(pattern, valid):
    async def entry(ctx):
        await lk.AgentSession().start(agent=lk.Agent(instructions="Welcome."), room=ctx.room)
        raise RuntimeError("cleanup failed")

    case = Case("host", entrypoint=entry, allow_app_errors=(pattern,), policy=ScriptedModel())
    result = run_case(case, require_valid=False)
    assert (result.invalid == []) is valid and result.report.valid is valid
    assert [e["data"] for e in result.events if e["kind"] == "app.raised"] == [
        {"where": "entrypoint", "error": "RuntimeError", "message": "cleanup failed"}
    ]
    assert len(result.report.app_errors) == 1 and "cleanup failed" in result.report.app_errors[0]


def test_livekit_case_clock_allowances_round_trip_and_default_to_strict():
    from test_clock import assert_case_clock_settings

    from earful.livekit import scenario
    from earful.livekit.cases import reserve_table

    assert_case_clock_settings(scenario, reserve_table)


def test_threading_excepthook_and_marked_error_recorded_in_app_raised():
    import threading

    from earful import BackendError
    from earful.core.schema import validate as validate_ledger

    async def entry(ctx):
        def worker():
            raise BackendError("marked thread error")

        t = threading.Thread(target=worker, name="bg-worker", daemon=True)
        t.start()
        t.join(timeout=2.0)
        await lk.AgentSession().start(agent=lk.Agent(instructions="Hi."), room=ctx.room)

    result = run_case(
        Case(
            name="thread_exc",
            entrypoint=entry,
            allow_daemon_threads=True,
            policy=ScriptedModel().otherwise(say="Hi."),
        ),
        require_valid=False,
    )
    raised = [e["data"] for e in result.events if e["kind"] == "app.raised"]
    assert any(
        item["where"] == "thread bg-worker"
        and item["error"] == "BackendError"
        and item.get("mark") == "backend_fault"
        for item in raised
    ), raised
    assert validate_ledger(result.events) == []
