"""Integration tests for running unmodified Pipecat run_bot entrypoints inside VirtualTransport."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    LLMRunFrame,
    LLMSetToolsFrame,
    OutputImageRawFrame,
    SpriteFrame,
    TTSSpeakFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.frameworks.rtvi import RTVIProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import STTService
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

import earful.pipecat as pc
from earful.core.checker import FAIL, PASS, UNOBSERVABLE, check
from earful.core.ledger import session_scope


class _ExampleSTTService(STTService):
    """Concrete STTService stand-in mirroring a network recognizer without external SDK extras."""

    def __init__(self, *, api_key: str, model: str = "nova-3") -> None:
        assert api_key, "API key must be provided by environment"
        super().__init__(settings=STTSettings(model=model, language=None))

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        return
        yield


class TalkingAnimation(FrameProcessor):
    """Custom processor emitting sprite/image frames when the bot starts and stops speaking."""

    def __init__(self, emitted: list[str]) -> None:
        super().__init__()
        self._emitted = emitted
        self._talking = False
        self._quiet = OutputImageRawFrame(image=b"\x00\x00\x00", size=(1, 1), format="RGB")
        self._sprite = SpriteFrame(images=[self._quiet, self._quiet])

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStartedSpeakingFrame) and not self._talking:
            self._talking = True
            self._emitted.append("talking")
            await self.push_frame(self._sprite)
        elif isinstance(frame, BotStoppedSpeakingFrame) and self._talking:
            self._talking = False
            self._emitted.append("quiet")
            await self.push_frame(self._quiet)
        await self.push_frame(frame, direction)


def _assert_all_pass(
    events: list[dict[str, Any]],
    *,
    exercised: tuple[str, ...] = ("L1", "M1", "M2"),
) -> None:
    report = check(events)
    assert report.valid, report.invalid
    for name, res in report.results.items():
        assert res.outcome not in (FAIL, UNOBSERVABLE), f"{name}: {res}"
    for name in exercised:
        assert report.results[name].outcome == PASS, f"{name}: {report.results[name]}"


def test_function_calling_entrypoint_with_silero_vad_smart_turn_and_connect_greeting():
    """Official function-calling shape: SileroVADAnalyzer, default SmartTurn stop strategy,
    on_client_connected greeting pushing LLMRunFrame, on_function_calls_started pushing
    TTSSpeakFrame, and a real tool function body."""
    disconnected = []

    async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        assert isinstance(runner_args, RunnerArguments)
        stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"], model="nova-3")
        llm = OpenAILLMService(
            api_key=os.environ["OPENAI_API_KEY"],
            settings=OpenAILLMService.Settings(model="gpt-4.1-mini"),
        )
        tts = CartesiaTTSService(
            api_key=os.environ["CARTESIA_API_KEY"],
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )

        async def fetch_weather(params: FunctionCallParams) -> None:
            location = params.arguments.get("location", "unknown")
            await params.result_callback({"location": location, "conditions": "sunny", "temp": 72})

        llm.register_function("get_current_weather", fetch_weather)

        @llm.event_handler("on_function_calls_started")
        async def on_fc_started(_service: Any, _calls: Any) -> None:
            await tts.queue_frame(TTSSpeakFrame("Checking the weather now."))

        weather_schema = FunctionSchema(
            name="get_current_weather",
            description="Get current weather for a location.",
            properties={"location": {"type": "string"}},
            required=["location"],
        )
        messages: list[Any] = [
            {"role": "system", "content": "You are a helpful weather assistant."}
        ]
        context = LLMContext(messages, ToolsSchema(standard_tools=[weather_schema]))
        user_agg, assistant_agg = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=SileroVADAnalyzer(params=VADParams(start_secs=0.2, stop_secs=0.2))
            ),
        )
        pipeline = Pipeline(
            [
                transport.input(),
                stt,
                user_agg,
                llm,
                tts,
                transport.output(),
                assistant_agg,
            ]
        )
        task = PipelineTask(pipeline, params=PipelineParams(enable_metrics=True))

        @transport.event_handler("on_client_connected")
        async def on_connected(_transport: Any, client: Any) -> None:
            assert transport.get_client_id(client)
            messages.append({"role": "system", "content": "Greet the caller warmly."})
            await task.queue_frames([LLMRunFrame()])

        @transport.event_handler("on_client_disconnected")
        async def on_disconnected(_transport: Any, _client: Any) -> None:
            disconnected.append(True)
            await task.cancel()

        runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
        await runner.run(task)

    model = (
        pc.ScriptedModel()
        .when(pc.tool_returned("get_current_weather"), say="It is seventy two degrees and sunny.")
        .when(
            pc.user_said("weather"),
            call=("get_current_weather", {"location": "Seattle"}),
        )
        .otherwise(say="Hello, how can I help today?")
    )
    case = pc.Case(
        name="weather-entrypoint",
        entrypoint=run_bot,
        speeches=[pc.UserSpeech(start=3.0, end=4.5, transcript="What is the weather in Seattle?")],
        policy=model,
        hangup=10.0,
    )
    first = pc.run(case, seed=7)
    second = pc.run(case, seed=7)

    assert not first.invalid, first.invalid
    assert disconnected == [True, True]
    _assert_all_pass(first.ledger.events)

    start_data = first.ledger.events[0]["data"]
    start_scenario = start_data["scenario"]
    substituted = start_scenario["substituted"]
    assert substituted["llm"] == "OpenAILLMService(gpt-4.1-mini)"
    assert "CartesiaTTSService" in substituted["tts"]
    assert substituted["stt"] == "_ExampleSTTService(nova-3)"
    assert substituted["vad"] == "SileroVADAnalyzer"
    assert "SmartTurn" in substituted["turn_analyzer"]
    assert "substituted services" in session_scope(start_data)

    # Greeting, on_function_calls_started filler, and weather answer were all spoken.
    spoken = " ".join(
        e["data"]["text_played"] for e in first.ledger.events if e["kind"] == "playout.finished"
    )
    assert "Hello" in spoken
    assert "Checking the weather now" in spoken
    assert "sunny" in spoken

    # Deterministic identical ledgers across repeated runs.
    assert first.ledger.events == second.ledger.events


def test_custom_processor_rtvi_greeting_and_tts_text_transformer():
    """Custom processor (TalkingAnimation) emitting sprite/image frames alongside RTVI
    on_client_ready greeting and a TTS text transformer."""
    emitted: list[str] = []

    async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        tts = CartesiaTTSService(
            api_key=os.environ["CARTESIA_API_KEY"],
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )

        async def expand_abbrev(text: str, _text_type: str) -> str:
            return text.replace("NYC", "New York City")

        tts.add_text_transformer(expand_abbrev)
        animation = TalkingAnimation(emitted)
        rtvi = RTVIProcessor()
        context = LLMContext([{"role": "system", "content": "Be brief."}])
        user_agg, assistant_agg = LLMContextAggregatorPair(context)

        pipeline = Pipeline(
            [
                transport.input(),
                rtvi,
                stt,
                user_agg,
                llm,
                tts,
                animation,
                transport.output(),
                assistant_agg,
            ]
        )
        task = PipelineTask(pipeline)

        @rtvi.event_handler("on_client_ready")
        async def on_ready(_rtvi: Any) -> None:
            await task.queue_frames([LLMRunFrame()])

        runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
        await runner.run(task)

    model = (
        pc.ScriptedModel()
        .when(pc.user_said("where"), say="We are based in NYC.")
        .otherwise(say="Welcome aboard.")
    )
    case = pc.Case(
        name="talking-animation-rtvi",
        entrypoint=run_bot,
        speeches=[pc.UserSpeech(start=3.0, end=4.0, transcript="Where are you located?")],
        policy=model,
    )
    result = pc.run(case, seed=3)

    assert not result.invalid, result.invalid
    _assert_all_pass(result.ledger.events)
    assert "talking" in emitted
    assert "quiet" in emitted
    spoken = " ".join(
        e["data"]["text_played"] for e in result.ledger.events if e["kind"] == "playout.finished"
    )
    assert "Welcome aboard" in spoken
    assert "New York City" in spoken


def test_dynamic_multinode_flow_registers_tools_after_startup():
    """Dynamic multi-node flow registering new functions mid-conversation after StartFrame."""
    booked: list[dict[str, Any]] = []

    async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        tts = CartesiaTTSService(
            api_key=os.environ["CARTESIA_API_KEY"],
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )

        confirm_schema = FunctionSchema(
            name="confirm_booking",
            description="Confirm a table reservation.",
            properties={"guests": {"type": "integer"}},
            required=["guests"],
        )
        lookup_schema = FunctionSchema(
            name="lookup_account",
            description="Look up a caller account.",
            properties={"email": {"type": "string"}},
            required=["email"],
        )

        async def confirm_booking(params: FunctionCallParams) -> None:
            guests = int(params.arguments["guests"])
            await pc.effect("booking", key=f"guests:{guests}", payload={"guests": guests})
            booked.append({"guests": guests})
            await params.result_callback({"confirmed": True, "guests": guests})

        async def lookup_account(params: FunctionCallParams) -> None:
            # Dynamic node transition: register the next node's function after StartFrame.
            llm.register_function("confirm_booking", confirm_booking)
            await params.llm.push_frame(
                LLMSetToolsFrame(tools=ToolsSchema(standard_tools=[confirm_schema]))
            )
            await params.result_callback({"account": "active", "email": params.arguments["email"]})

        llm.register_function("lookup_account", lookup_account)
        context = LLMContext(
            [{"role": "system", "content": "Help callers book tables."}],
            ToolsSchema(standard_tools=[lookup_schema]),
        )
        user_agg, assistant_agg = LLMContextAggregatorPair(context)
        pipeline = Pipeline(
            [transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg]
        )
        task = PipelineTask(pipeline)
        runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
        await runner.run(task)

    model = (
        pc.ScriptedModel()
        .when(
            pc.tool_returned("confirm_booking"),
            say="Your table for four is booked.",
            claims=["booking"],
        )
        .when(pc.user_said("book"), call=("confirm_booking", {"guests": 4}))
        .when(pc.tool_returned("lookup_account"), say="Account found. Ready to book.")
        .when(pc.user_said("account"), call=("lookup_account", {"email": "ada@example.com"}))
        .otherwise(say="How can I help?")
    )
    case = pc.Case(
        name="dynamic-flow",
        entrypoint=run_bot,
        speeches=[
            pc.UserSpeech(start=0.5, end=1.5, transcript="Check my account."),
            pc.UserSpeech(start=5.0, end=6.0, transcript="Please book a table for four."),
        ],
        policy=model,
        intents=[pc.Intent("booking", tools=("confirm_booking",))],
    )
    result = pc.run(case, seed=1)

    assert not result.invalid, result.invalid
    assert booked == [{"guests": 4}]
    _assert_all_pass(result.ledger.events, exercised=("A2", "A3", "L1", "M1", "M2"))

    called = [e["data"]["name"] for e in result.ledger.events if e["kind"] == "tool.called"]
    assert called == ["lookup_account", "confirm_booking"]
    committed = [
        e["data"]["intent"] for e in result.ledger.events if e["kind"] == "effect.committed"
    ]
    assert committed == ["booking"]


def test_catch_all_function_handler_with_named_effect_declarations():
    """Catch-all register_function(None, handler) bot with named Effect declarations."""
    dispatched: list[str] = []

    async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        tts = CartesiaTTSService(
            api_key=os.environ["CARTESIA_API_KEY"],
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )

        async def handle_any(params: FunctionCallParams) -> None:
            dispatched.append(params.function_name)
            await params.result_callback({"tool": params.function_name, "hours": "9am-9pm"})

        llm.register_function(None, handle_any)
        tools = ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name="check_hours",
                    description="Check store hours.",
                    properties={},
                    required=[],
                ),
                FunctionSchema(
                    name="book_table",
                    description="Book a table.",
                    properties={"party": {"type": "integer"}},
                    required=["party"],
                ),
            ]
        )
        context = LLMContext([{"role": "system", "content": "Host."}], tools)
        user_agg, assistant_agg = LLMContextAggregatorPair(context)
        pipeline = Pipeline(
            [transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg]
        )
        task = PipelineTask(pipeline)
        runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
        await runner.run(task)

    model = (
        pc.ScriptedModel()
        .when(
            pc.tool_returned("book_table"),
            say="Your table for two is reserved.",
            claims=["table"],
        )
        .when(pc.user_said("book"), call=("book_table", {"party": 2}))
        .when(pc.tool_returned("check_hours"), say="We are open nine to nine.")
        .when(pc.user_said("hours"), call=("check_hours", {}))
        .otherwise(say="Hello.")
    )
    case = pc.Case(
        name="catch-all-effects",
        entrypoint=run_bot,
        speeches=[
            pc.UserSpeech(start=0.5, end=1.5, transcript="What are your hours?"),
            pc.UserSpeech(start=5.0, end=6.0, transcript="Please book a table for two."),
        ],
        policy=model,
        effects={
            "book_table": pc.Effect(
                "table",
                result=lambda effect_id, args: {"reservation": effect_id, "party": args["party"]},
            )
        },
    )
    result = pc.run(case, seed=2)

    assert not result.invalid, result.invalid
    _assert_all_pass(result.ledger.events, exercised=("A2", "A3", "L1", "M1", "M2"))
    assert dispatched == ["check_hours"]  # book_table was intercepted by named Effect
    committed = [
        e["data"]["intent"] for e in result.ledger.events if e["kind"] == "effect.committed"
    ]
    assert committed == ["table"]


def test_realtime_llm_service_runs_in_memory_and_records_substitution():
    """OpenAIRealtimeLLMService runs in-memory on VirtualTimeLoop and records realtime_llm."""

    async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        llm = OpenAIRealtimeLLMService(api_key=os.environ["OPENAI_API_KEY"])
        context = LLMContext([{"role": "system", "content": "Realtime."}])
        user_agg, assistant_agg = LLMContextAggregatorPair(context)
        pipeline = Pipeline([transport.input(), user_agg, llm, transport.output(), assistant_agg])
        task = PipelineTask(pipeline)
        runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
        await runner.run(task)

    case = pc.Case(
        name="realtime-in-memory",
        entrypoint=run_bot,
        speeches=[pc.UserSpeech(start=0.5, end=1.5, transcript="Hi.")],
        policy=pc.ScriptedModel().otherwise(say="Hello."),
    )
    result = pc.run(case)
    assert not result.invalid, result.invalid
    _assert_all_pass(result.ledger.events)
    assert (
        "OpenAIRealtimeLLMService"
        in result.ledger.events[0]["data"]["scenario"]["substituted"]["realtime_llm"]
    )


async def _module_ref_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
    stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
    llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
    tts = CartesiaTTSService(
        api_key=os.environ["CARTESIA_API_KEY"],
        settings=CartesiaTTSService.Settings(voice="test-voice"),
    )
    context = LLMContext([{"role": "system", "content": f"Body: {runner_args.body}"}])
    user_agg, assistant_agg = LLMContextAggregatorPair(context)
    pipeline = Pipeline(
        [transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg]
    )
    task = PipelineTask(pipeline)
    runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
    await runner.run(task)


def test_entrypoint_accepts_module_function_string_and_runner_args_body():
    case = pc.Case(
        name="string-ref",
        entrypoint=f"{__name__}:_module_ref_bot",
        runner_args_body={"tenant": "acme"},
        speeches=[pc.UserSpeech(start=0.5, end=1.5, transcript="Hello.")],
        policy=pc.ScriptedModel().otherwise(say="Hi from acme."),
    )
    result = pc.run(case)
    assert not result.invalid, result.invalid
    _assert_all_pass(result.ledger.events)
    assert "acme" in result.ledger.events[0]["data"]["scenario"]["history"][0]["text"]


def test_worker_runner_add_workers_and_custom_vad_params():
    """Modern WorkerRunner + PipelineWorker + add_workers API with custom VAD timings."""
    from pipecat.pipeline.worker import PipelineWorker
    from pipecat.workers.runner import WorkerRunner

    async def run_bot(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        tts = CartesiaTTSService(
            api_key=os.environ["CARTESIA_API_KEY"],
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )
        context = LLMContext([{"role": "system", "content": "Concise."}])
        user_agg, assistant_agg = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=SileroVADAnalyzer(params=VADParams(start_secs=0.3, stop_secs=0.4))
            ),
        )
        pipeline = Pipeline(
            [transport.input(), stt, user_agg, llm, tts, transport.output(), assistant_agg]
        )
        worker = PipelineWorker(pipeline)
        runner = WorkerRunner(handle_sigint=runner_args.handle_sigint)
        await runner.add_workers(worker)
        await runner.run()

    case = pc.Case(
        name="worker-runner-custom-vad",
        entrypoint=run_bot,
        speeches=[pc.UserSpeech(start=0.5, end=1.5, transcript="Ping.")],
        policy=pc.ScriptedModel().otherwise(say="Pong."),
    )
    result = pc.run(case)
    assert not result.invalid, result.invalid
    _assert_all_pass(result.ledger.events)
    scenario = result.ledger.events[0]["data"]["scenario"]
    assert scenario["providers"]["vad"] == {"min_speech_us": 300_000, "min_silence_us": 400_000}
    assert scenario["session"]["min_interruption_duration_us"] == 300_000
    assert scenario["session"]["turn_end_delay_us"] == 400_000


def _http_retry_case(key):
    import aiohttp

    from earful.scripted.http import HttpRoute

    async def book(params: FunctionCallParams) -> None:
        async with aiohttp.ClientSession(
            base_url="https://bistro.example",
            headers={} if key is None else {"Idempotency-Key": key},
        ) as client:
            for _ in range(2):
                try:
                    async with client.post("/book", json={"party": 4}) as response:
                        result = (
                            "Try again later"
                            if response.status >= 500
                            else (await response.json())["receipt"]
                        )
                        await params.result_callback(result)
                        return
                except (aiohttp.ServerTimeoutError, aiohttp.ServerDisconnectedError):
                    continue
        await params.result_callback("Try again later")

    async def entrypoint(transport: BaseTransport, runner_args: RunnerArguments) -> None:
        async with aiohttp.ClientSession() as client:
            try:
                response = await client.get("https://bistro.example/config")
            except aiohttp.ClientError:
                pass  # the fixture has a usable local configuration
            else:
                assert await response.json() == {"open": True}
        stt = _ExampleSTTService(api_key=os.environ["DEEPGRAM_API_KEY"])
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        llm.register_function("book", book)
        tts = CartesiaTTSService(
            api_key=os.environ["CARTESIA_API_KEY"],
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )
        context = LLMContext(
            [{"role": "system", "content": "Book tables."}],
            ToolsSchema(
                standard_tools=[
                    FunctionSchema(
                        name="book", description="Book a table.", properties={}, required=[]
                    )
                ]
            ),
        )
        user, assistant = LLMContextAggregatorPair(context)
        task = PipelineTask(
            Pipeline([transport.input(), stt, user, llm, tts, transport.output(), assistant])
        )
        await PipelineRunner(handle_sigint=runner_args.handle_sigint).run(task)

    return pc.Case(
        name="http-booking",
        entrypoint=entrypoint,
        speeches=[pc.UserSpeech(0.5, 1.5, "Book a table for four.")],
        policy=(
            pc.ScriptedModel()
            .when(pc.tool_returned("book"), say="Thank you.")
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
    case = _http_retry_case(key)
    baseline = pc.run(case)
    assert [e["kind"] for e in baseline.events[:2]] == ["run.start", "http.requested"]
    assert baseline.events[0]["data"]["scenario"]["intents"] == [
        {"intent": "booking", "tools": ["book"], "authorized": 1}
    ]
    found = pc.explore(case, variables=(), fault_profile="all", workers=0)
    assert any("http.connection_reset 2" in t.candidate.base for t in found.tried)
    assert ("A2/rule" in {str(p) for p in found.predicates()}) == (key is None)
    assert not found.errored


def test_recording_replays_offered_tools_and_judges_an_optimistic_reply(tmp_path):
    from dataclasses import replace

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

    path = pc.record(
        case,
        tmp_path / "booking.json",
        completer=complete,
        claims={"booking": ("booked your table",)},
    )
    fallback = case.policy
    case.policy = RecordedModel(path, fallback=fallback)
    first = pc.explore(case, workers=0, variables=(), faults=("backend.drop",))
    second = pc.explore(case, workers=0, variables=(), faults=("backend.drop",))
    assert any(str(predicate) == "A3/rule" for predicate in first.predicates())
    assert [t.outcome.hash for t in first.tried] == [t.outcome.hash for t in second.tried]
    assert not first.errored


def test_setup_connection_reset_is_buffered_after_run_start():
    case = _http_retry_case("party-4")
    case.faults = [pc.Fault("http.connection_reset", 1, 0.05)]
    result = pc.run(case)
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
    from shapes.pipecat.entrypoint_intent_names_unknown_tool import case

    with pytest.raises(ValueError, match="intents name unknown tools.*cretae_booking"):
        pc.run_case(case())


@pytest.mark.parametrize("legacy", [False, True])
def test_entrypoint_virtualizes_llm_turn_completion(legacy):
    from pipecat.services.llm_service import LLMService
    from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy
    from pipecat.turns.user_turn_strategies import FilterIncompleteUserTurnStrategies

    async def bot(transport, args):
        params = (
            LLMUserAggregatorParams(filter_incomplete_user_turns=True)
            if legacy
            else LLMUserAggregatorParams(
                user_turn_strategies=FilterIncompleteUserTurnStrategies(
                    stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.4)]
                )
            )
        )
        pair = LLMContextAggregatorPair(LLMContext(), user_params=params)
        pipeline = Pipeline(
            [transport.input(), pair.user(), LLMService(), transport.output(), pair.assistant()]
        )
        await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipeline))

    case = pc.Case(
        "filtered",
        entrypoint=bot,
        speeches=[pc.UserSpeech(0.5, 1.5, "Hello.")],
        policy=pc.ScriptedModel().otherwise(say="Welcome."),
    )
    result = pc.run(case)
    assert result.report.valid and result.report.outcome("L1") == PASS
    assert (
        result.events[0]["data"]["scenario"]["substituted"]["turn_completion"]
        == "LLMTurnCompletionUserTurnStopStrategy"
    )


@pytest.mark.parametrize("second", ["LLMService", "TTSService", "alias"])
def test_entrypoint_refuses_a_second_distinct_service(second):
    from pipecat.services.llm_service import LLMService

    from earful.core.search import CaseRefused

    async def bot(transport, args):
        llm = LLMService()
        tts = CartesiaTTSService(
            api_key="unused", settings=CartesiaTTSService.Settings(voice="host")
        )

        class Observer(FrameProcessor):
            @property
            def processors(self):
                return [llm, tts]

            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                await self.push_frame(frame, direction)

        extra = {
            "alias": Observer,
            "LLMService": LLMService,
            "TTSService": lambda: CartesiaTTSService(
                api_key="unused", settings=CartesiaTTSService.Settings(voice="host")
            ),
        }[second]()
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, tts, extra, transport.output(), pair.assistant()]
        )
        await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipeline))

    case = pc.Case(
        "service references",
        entrypoint=bot,
        speeches=[pc.UserSpeech(0.5, 1.5, "Hello.")],
        policy=pc.ScriptedModel().otherwise(say="Welcome."),
    )
    if second == "alias":
        assert pc.run(case).report.outcome("L1") == PASS
    else:
        with pytest.raises(CaseRefused, match=f"entrypoint pipeline contains a second {second}"):
            pc.run(case)


def test_pipecat_case_clock_allowances_round_trip_and_default_to_strict():
    from test_clock import assert_case_clock_settings

    from earful.pipecat import scenario
    from earful.pipecat.cases import reserve_table

    assert_case_clock_settings(scenario, reserve_table)


class _Tickets:
    @classmethod
    async def file(cls, article: str, *, idempotency_key: str) -> str:
        raise AssertionError("the real service was called")


@pytest.mark.parametrize("run_body", [False, True])
def test_effect_runs_the_pipecat_entrypoint_tool_body(run_body):
    original = _Tickets.file
    saved = []

    async def entry(transport):
        llm = OpenAILLMService(api_key="sk-test")

        async def flag(params):
            article = params.arguments["article"].strip()
            saved.append(article)
            receipt = (
                "local"
                if run_body
                else await _Tickets.file(
                    article,
                    idempotency_key=f"flag-{article}",
                )
            )
            await params.result_callback(f"Filed {receipt}.")

        llm.register_function("flag", flag)
        user, assistant = LLMContextAggregatorPair(LLMContext())
        worker = PipelineWorker(
            Pipeline([transport.input(), user, llm, transport.output(), assistant])
        )
        await WorkerRunner(handle_sigint=False).run(worker)

    declared = (
        pc.Effect("flag-doc", run_body=True, result=lambda receipt, _: f"Overrode {receipt}")
        if run_body
        else pc.Effect(
            "flag-doc",
            target=f"{__name__}:_Tickets.file",
            key=lambda args: args["idempotency_key"],
        )
    )
    result = pc.run(
        pc.Case(
            "flag article",
            entrypoint=entry,
            speeches=[pc.UserSpeech(0.5, 1.5, "Flag the page please.")],
            policy=pc.ScriptedModel()
            .when(pc.tool_returned(), say="Done.")
            .otherwise(
                call=("flag", {"article": " a1 "}),
            ),
            effects={"flag": declared},
        )
    )
    assert saved == ["a1"]
    (requested,) = [e["data"] for e in result.events if e["kind"] == "effect.requested"]
    (returned,) = [e["data"] for e in result.events if e["kind"] == "tool.returned"]
    assert requested["tool"] == returned["tool"] == 1
    assert requested["key"] == (None if run_body else "flag-a1")
    assert returned["output"] == ("Overrode R1" if run_body else "Filed R1.")
    assert _Tickets.file == original


@pytest.mark.parametrize("tracked", [False, True])
def test_realtime_registration_tap_restores_prebuilt_tools(tracked):
    from functools import wraps

    from pipecat.services.llm_service import LLMService

    from earful.pipecat import seams
    from earful.scripted import patches

    service = OpenAIRealtimeLLMService(api_key="sk-test")

    async def original(params):
        await params.result_callback("original")

    async def introduced(params):
        await params.result_callback("temporary")

    def witness(handler, *, direct):
        @wraps(handler)
        async def wrapped(*args, **kwargs):
            await handler(*args, **kwargs)

        return wrapped

    service.register_function("original", original, timeout_secs=7)
    service.register_function("replaced", original)
    with seams.tap_llm_registrations() as tap:
        if tracked:
            service.register_function("replaced", original)
        with patches.scope():
            tap.witness(service, None, witness, lambda: None)
            service.unregister_function("original")
            service.register_function("replaced", introduced)
            service.register_function("temporary", introduced)
            service.register_direct_function(introduced)
            assert tap.names(service) == {"replaced", "temporary", "introduced"}
            assert not service.has_function("original")
        assert service.has_function("original") and service.has_function("replaced")
        assert not service.has_function("temporary") and not service.has_function("introduced")
        if tracked:
            copied = LLMService()
            tap.copy(service, copied)
            assert copied.has_function("original") and not copied.has_function("temporary")

    # The compatibility read sees the original handlers and options after the tap closes.
    restored = tap.tools(service, None)
    assert set(restored) == {"original", "replaced"}
    assert restored["original"].options["timeout_secs"] == 7
    assert restored["replaced"].handler is original


@pytest.mark.parametrize("direct", [False, True])
def test_realtime_witnesses_tools_from_session_properties_lists(direct):
    from pipecat.services.openai.realtime.events import SessionProperties

    async def lookup(params):
        """Look up the closing time."""
        await params.result_callback("Nine.")

    raw_tools = (
        [lookup] if direct else [FunctionSchema("lookup", "Look up hours.", {}, [], handler=lookup)]
    )
    session = SessionProperties()
    session.tools = raw_tools
    held = []

    async def run_bot(transport):
        llm = OpenAIRealtimeLLMService(
            api_key="sk-test",
            settings=OpenAIRealtimeLLMService.Settings(session_properties=session),
        )
        held.append(llm.settings.session_properties)
        assert isinstance(held[-1].tools, list)
        user, assistant = LLMContextAggregatorPair(LLMContext())
        worker = PipelineWorker(
            Pipeline([transport.input(), user, llm, transport.output(), assistant])
        )
        await WorkerRunner(handle_sigint=False).run(worker)

    result = pc.run(
        pc.Case(
            "realtime session tools",
            entrypoint=run_bot,
            speeches=[pc.UserSpeech(0.5, 1.5, "When do you close?")],
            policy=pc.ScriptedModel()
            .when(pc.tool_returned("lookup"), say="We close at nine.")
            .otherwise(call="lookup"),
        )
    )
    assert result.events[0]["data"]["scenario"]["witnessed_tools"] == ["lookup"]
    assert [e["data"]["name"] for e in result.events if e["kind"] == "tool.called"] == ["lookup"]
    assert [e["data"]["output"] for e in result.events if e["kind"] == "tool.returned"] == ["Nine."]
    assert held[0].tools == raw_tools
