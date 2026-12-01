"""LiveKit speech-to-speech RealtimeModel integration tests."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit.agents import llm as lk_llm

from earful import expect
from earful.livekit import (
    Case,
    Claim,
    Fault,
    Intent,
    Reply,
    ScriptedModel,
    ToolCall,
    UserSpeech,
    effect,
    metamorphic,
    run_case,
)
from earful.livekit.cases import LONG_REPLY


class _StubRealtimeModel(lk_llm.RealtimeModel):
    """Minimal stand-in for an external provider's RealtimeModel (e.g. OpenAI/Google)."""

    def __init__(self, model: str = "gpt-realtime-test") -> None:
        from earful.livekit import seams

        super().__init__(
            capabilities=seams.realtime_capabilities(
                message_truncation=True,
                turn_detection=True,
                user_transcription=True,
                auto_tool_reply_generation=False,
                audio_output=True,
                manual_function_calls=False,
            )
        )
        self._model_name = model

    @property
    def model(self) -> str:
        return self._model_name

    def session(self, *, turn_detection_disabled: bool = False) -> Any:
        raise AssertionError("external realtime session must never be opened")

    async def aclose(self) -> None:
        pass


class _BookingRealtimeAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You take restaurant bookings over realtime audio.")

    @lk.function_tool
    async def create_booking(self, guests: int) -> str:
        """Book a table.

        Args:
            guests: Number of guests
        """
        receipt = await effect("book-table", {"guests": guests})
        return f"Confirmed booking {receipt} for {guests} guests."


async def _realtime_entrypoint(ctx: Any) -> None:
    await ctx.connect()
    session: Any = lk.AgentSession(llm=_StubRealtimeModel("gpt-realtime-2025"))
    await session.start(_BookingRealtimeAgent(), room=ctx.room)


def test_livekit_realtime_multi_turn_and_tool_effects_are_deterministic():
    def _policy(items: list[dict[str, Any]]) -> Reply:
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Your table for four is booked.", claims=(Claim("book-table"),))
        return Reply(
            text="One moment while I book that.",
            tool_calls=(ToolCall("create_booking", '{"guests": 4}'),),
        )

    case = Case(
        name="lk_realtime_booking",
        entrypoint=_realtime_entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Book a table for four tonight.")],
        policy=_policy,
        intents=[Intent("book-table", tools=("create_booking",))],
    )
    res1 = run_case(case, seed=7)
    res2 = run_case(case, seed=7)

    assert res1.hash == res2.hash
    header = res1.events[0]["data"]["scenario"]
    assert "realtime_model" in header["substituted"]
    assert "_StubRealtimeModel(gpt-realtime-2025)" in header["substituted"]["realtime_model"]
    assert res1.report.results["A1"].outcome == "not_exercised"
    assert res1.report.results["A2"].outcome == "pass"
    assert res1.report.results["A3"].outcome == "pass"
    assert res1.report.results["L1"].outcome == "pass"
    assert res1.report.results["M1"].outcome == "pass"
    assert res1.report.results["M2"].outcome == "pass"

    rule = expect(
        "effect_before_claim",
        expect.before(
            expect.effect_committed(intent="book-table"),
            expect.word_played(claim="book-table"),
        ),
    )
    assert rule.evaluate(res1.events).outcome == "pass"


def test_livekit_realtime_barge_in_truncation_and_reconnect_fault():
    async def _menu_entrypoint(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_StubRealtimeModel())
        await session.start(lk.Agent(instructions="Menu host."), room=ctx.room)

    def _policy(items: list[dict[str, Any]]) -> Reply:
        last_user = next(
            (
                i.get("text") or ""
                for i in reversed(items)
                if i["type"] == "message" and i.get("role") == "user"
            ),
            "",
        ).lower()
        if "stop" in last_user:
            return Reply(text="Okay, stopping now.")
        return Reply(text=LONG_REPLY, ttft=0.05, duration=0.2)

    case = Case(
        name="lk_realtime_barge_in",
        entrypoint=_menu_entrypoint,
        speeches=[
            UserSpeech(start=0.5, end=1.5, transcript="Tell me the menu."),
            UserSpeech(start=3.5, end=4.3, transcript="Stop."),
        ],
        policy=_policy,
        min_interruption_duration=0.05,
        faults=[Fault("tts.reconnect_delay", 1, 0.3)],
    )
    res = run_case(case)
    truncs = [e for e in res.events if e["kind"] == "realtime.truncated"]
    assert truncs, "expected LiveKit realtime session to send truncate() on barge-in"
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "tts.reconnect_delay"
        for e in res.events
    )
    assert res.report.results["M1"].outcome == "pass"
    assert res.report.results["L1"].outcome == "pass"
    assert res.report.results["L2"].outcome == "pass"
    req2 = next(e for e in res.events if e["kind"] == "llm.request" and e["data"]["call"] == 2)
    kept_asst = next(
        it["text"]
        for it in req2["data"]["items"]
        if it["type"] == "message" and it["role"] == "assistant"
    )
    assert kept_asst and len(kept_asst.split()) < len(LONG_REPLY.split())


def test_livekit_realtime_metamorphic_runs_unchanged():
    async def _simple_entrypoint(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_StubRealtimeModel())
        await session.start(lk.Agent(instructions="Greeter."), room=ctx.room)

    case = Case(
        name="lk_realtime_meta",
        entrypoint=_simple_entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hello there, welcome."),
    )
    rep = metamorphic(case, relations=("retry-idempotency",), max_runs=5)
    assert rep.passed
