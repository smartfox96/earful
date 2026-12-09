"""Regression tests for LiveKit adapter single slips (LK4, LK9, LK10, LK13, LK15)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit import rtc

from earful.core.checker import PASS
from earful.core.ledger import Ledger
from earful.core.search import CaseRefused
from earful.livekit import (
    Case,
    Effect,
    Intent,
    ScriptedModel,
    UserSpeech,
    run_case,
    tool_returned,
    user_said,
)
from earful.livekit.sink import ClockedSink
from earful.scripted.parties.voice import StampTable


def test_lk4_session_say_with_async_text_and_audio_streams_waits_for_both():
    async def _say_text() -> AsyncIterator[str]:
        yield "Hello "
        await asyncio.sleep(0.05)
        yield "caller."

    async def _say_audio() -> AsyncIterator[rtc.AudioFrame]:
        yield rtc.AudioFrame(
            data=b"\x00\x00" * 480,
            sample_rate=24000,
            num_channels=1,
            samples_per_channel=480,
        )
        await asyncio.sleep(0.05)

    class _Agent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Helper.")

    async def _entry(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession()
        await session.start(agent=_Agent(), room=ctx.room)
        handle = session.say(_say_text(), audio=_say_audio())
        await handle.wait_for_playout()

    res = run_case(
        Case(
            name="lk4_async_say",
            entrypoint=_entry,
            speeches=[UserSpeech(1.5, 2.0, "Thanks.")],
            policy=ScriptedModel().otherwise(say="You are welcome."),
        )
    )
    assert res.report.valid, res.report.invalid
    assert not [e for e in res.events if e["kind"] == "app.raised"]


def test_lk9_raw_function_tool_unwraps_raw_arguments_for_ledger_and_effect():
    raw_schema = {
        "name": "book_table",
        "description": "Book a restaurant table.",
        "parameters": {
            "type": "object",
            "properties": {"party_size": {"type": "integer"}, "date": {"type": "string"}},
            "required": ["party_size", "date"],
        },
    }

    class _BookingAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Book tables.")

        @lk.function_tool(raw_schema=raw_schema)
        async def book_table(self, raw_arguments: dict[str, Any]) -> str:
            return f"booked {raw_arguments['party_size']} on {raw_arguments['date']}"

    res = run_case(
        Case(
            name="lk9_raw_tool",
            agent=_BookingAgent,
            speeches=[UserSpeech(0.5, 1.0, "Book a table for four on Friday.")],
            policy=ScriptedModel()
            .when(tool_returned("book_table"), say="Your table is booked.", claims=["book"])
            .when(
                user_said("Book"),
                say="Booking now.",
                call=("book_table", {"party_size": 4, "date": "Friday"}),
            )
            .otherwise(say="Hello."),
            intents=[Intent("book", tools=("book_table",))],
            effects={
                "book_table": Effect(
                    "book",
                    payload=lambda args: {"party_size": args["party_size"], "date": args["date"]},
                    key=lambda args: f"{args['date']}:{args['party_size']}",
                )
            },
        )
    )
    assert res.report.valid, res.report.invalid
    assert res.report.outcome("A3") == PASS
    called = [e for e in res.events if e["kind"] == "tool.called"]
    assert len(called) == 1
    assert called[0]["data"]["arguments"] == {"party_size": 4, "date": "Friday"}


def test_lk10_shutdown_reason_passed_and_raising_callback_captured_without_stopping_others():
    seen: list[str] = []

    class _Agent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Helper.")

    async def _entry(ctx: lk.JobContext) -> None:
        async def _bad_cb(reason: str) -> None:
            seen.append(f"bad:{reason}")
            raise RuntimeError("shutdown boom")

        async def _good_cb(reason: str) -> None:
            seen.append(f"good:{reason}")

        ctx.add_shutdown_callback(_bad_cb)
        ctx.add_shutdown_callback(_good_cb)
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession()
        await session.start(agent=_Agent(), room=ctx.room)
        ctx.shutdown(reason="caller_done")

    res = run_case(
        Case(
            name="lk10_shutdown_callbacks",
            entrypoint=_entry,
            speeches=[UserSpeech(0.5, 1.0, "Goodbye.")],
            policy=ScriptedModel().otherwise(say="See you later."),
        ),
        require_valid=False,
    )
    assert not res.report.valid
    assert seen == ["bad:caller_done", "good:caller_done"]
    raised = [e for e in res.events if e["kind"] == "app.raised"]
    assert len(raised) == 1
    assert raised[0]["data"]["error"] == "RuntimeError"
    assert "shutdown boom" in raised[0]["data"]["message"]
    assert raised[0]["data"]["where"] == "shutdown callback"


def test_lk13_clocked_sink_zero_sample_flush_and_clear_finish_segment():
    async def _run() -> None:
        ledger = Ledger(lambda: 0)
        ledger.append(
            "harness",
            "run.start",
            scenario={"name": "lk13"},
            seed=0,
            framework={"name": "livekit-agents", "version": "1.9.1"},
            config={},
        )
        sink = ClockedSink(ledger, StampTable(24000))
        empty = rtc.AudioFrame(
            data=b"",
            sample_rate=24000,
            num_channels=1,
            samples_per_channel=0,
        )
        await sink.capture_frame(empty)
        sink.flush()
        assert sink._segment is None

        await sink.capture_frame(empty)
        sink.clear_buffer()
        assert sink._segment is None

    asyncio.run(_run())


def test_lk15_second_agent_session_in_entrypoint_is_refused():
    class _Agent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Helper.")

    async def _entry(ctx: lk.JobContext) -> None:
        await ctx.connect()
        first: lk.AgentSession[Any] = lk.AgentSession()
        await first.start(agent=_Agent(), room=ctx.room)
        lk.AgentSession()

    with pytest.raises(CaseRefused, match="more than one AgentSession"):
        run_case(
            Case(
                name="lk15_two_sessions",
                entrypoint=_entry,
                speeches=[UserSpeech(0.5, 1.0, "Hi.")],
                policy=ScriptedModel().otherwise(say="Hello."),
            )
        )


def test_cl7_and_cl14_scaffold_aliases_shadowed_name_and_uses_entrypoint_filename(
    tmp_path, monkeypatch
):
    from earful.livekit.scaffold import scaffold

    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "shadow_app.py").write_text(
        "import livekit.agents as lk\n"
        "class model(lk.Agent):\n"
        "    def __init__(self):\n"
        "        super().__init__(instructions='Help.')\n"
        "async def run_entry(ctx: lk.JobContext):\n"
        "    await lk.AgentSession().start(agent=model(), room=ctx.room)\n"
    )
    made_cls = scaffold("shadow_app.py:model", directory=tmp_path)
    assert "from shadow_app import model as _target" in made_cls.source
    assert "agent=_target," in made_cls.source

    made_ep = scaffold("shadow_app.py:run_entry", directory=tmp_path)
    assert made_ep.filename == "test_run_entry.py"


def test_sa2_relative_turns_keep_case_delays():
    from earful.livekit import Delay, Turn

    class _Agent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Helper.")

    no_delay = run_case(
        Case(
            name="sa2_no_delay",
            agent=_Agent,
            speeches=[UserSpeech(0.5, 1.0, "First."), Turn("Second.", gap=0.5)],
            policy=ScriptedModel().otherwise(say="Sure."),
        )
    )
    with_delay = run_case(
        Case(
            name="sa2_with_delay",
            agent=_Agent,
            speeches=[UserSpeech(0.5, 1.0, "First."), Turn("Second.", gap=0.5)],
            policy=ScriptedModel().otherwise(say="Sure."),
            delays=[Delay("llm.ttft", 1, 2.0)],
        )
    )
    t0 = no_delay.events[0]["data"]["scenario"]["speeches"][1]["start_us"]
    t1 = with_delay.events[0]["data"]["scenario"]["speeches"][1]["start_us"]
    assert t1 - t0 >= 1_500_000


def test_sa9_http_default_response_keeps_backend_receipt():
    import aiohttp

    from earful.livekit import HttpRoute

    seen_receipts: list[Any] = []

    class _HttpAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Helper.")

        @lk.function_tool()
        async def submit(self) -> str:
            async with (
                aiohttp.ClientSession() as client,
                client.post(
                    "https://api.example/orders",
                    json={"item": "book", "receipt": "spoofed"},
                ) as resp,
            ):
                body = await resp.json()
                seen_receipts.append(body["receipt"])
                return f"receipt {body['receipt']}"

    res = run_case(
        Case(
            name="sa9_receipt",
            agent=_HttpAgent,
            speeches=[UserSpeech(0.5, 1.0, "Order a book.")],
            policy=ScriptedModel()
            .when(tool_returned("submit"), say="Ordered.", claims=["order"])
            .otherwise(say="Ordering.", call=("submit", {})),
            intents=[Intent("order", tools=("submit",))],
            http=[HttpRoute("POST", "https://api.example/orders", intent="order")],
        )
    )
    assert res.report.valid, res.report.invalid
    assert len(seen_receipts) == 1
    assert seen_receipts[0] != "spoofed"


def test_piece7_livekit_realtime_say_with_tts_and_sys_exit_entrypoint():
    class _StubRealtime(lk.llm.RealtimeModel):
        def __init__(self) -> None:
            super().__init__(
                capabilities=lk.llm.RealtimeCapabilities(
                    message_truncation=True,
                    turn_detection=True,
                    user_transcription=True,
                    auto_tool_reply_generation=False,
                    audio_output=True,
                    manual_function_calls=True,
                )
            )

        @property
        def model(self) -> str:
            return "gpt-realtime-test"

        @property
        def provider(self) -> str:
            return "openai"

        def session(self, *_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("real realtime session must not open")

        async def aclose(self) -> None:
            pass

    class _SayAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Greeter.")

        async def on_enter(self) -> None:
            self.session.say("Welcome aboard.")

    async def _rt_say_entry(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(llm=_StubRealtime(), tts="cartesia/sonic-2")
        await session.start(agent=_SayAgent(), room=ctx.room)

    res = run_case(
        Case(
            name="lk_rt_say_with_tts",
            entrypoint=_rt_say_entry,
            speeches=[UserSpeech(1.5, 2.0, "Hello.")],
            policy=ScriptedModel().otherwise(say="Good to meet you."),
        )
    )
    assert res.report.valid, res.report.invalid
    assert any(
        e["kind"] == "tts.synthesized" and e["data"]["text"] == "Welcome aboard."
        for e in res.events
    )

    async def _exits(_ctx: lk.JobContext) -> None:
        raise SystemExit(1)

    with pytest.raises(CaseRefused, match=r"sys\.exit\(1\)"):
        run_case(
            Case(
                name="lk_sys_exit",
                entrypoint=_exits,
                speeches=[UserSpeech(0.5, 1.0, "Hi.")],
                policy=ScriptedModel().otherwise(say="Hello."),
            )
        )
