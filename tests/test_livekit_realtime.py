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


def test_livekit_lifecycle_faults_and_realtime_tts_faults():
    class _KeyedBookingAgent(lk.Agent):
        def __init__(self, *, keyed: bool) -> None:
            super().__init__(instructions="Book tables.")
            self._keyed = keyed

        @lk.function_tool
        async def create_booking(self, guests: int) -> str:
            """Book a table.

            Args:
                guests: Number of guests
            """
            receipt = await effect(
                "book-table",
                {"guests": guests},
                key=f"guests-{guests}" if self._keyed else None,
            )
            return f"Confirmed {receipt}."

    def _booking_policy(items: list[dict[str, Any]]) -> Reply:
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Your table is booked.", claims=(Claim("book-table"),))
        return Reply(
            text="One moment.",
            tool_calls=(ToolCall("create_booking", '{"guests": 2}'),),
        )

    # 1. user.mid_speech_hangup cuts speech 1 at midpoint and emits valid user.hangup
    mid = run_case(
        Case(
            name="lk_mid_speech",
            agent=lambda: lk.Agent(instructions="Help."),
            speeches=[UserSpeech(0.5, 1.5, "Tell me about the specials tonight.")],
            policy=ScriptedModel().otherwise(say="Sure."),
            hangup=3.0,
            faults=[Fault("user.mid_speech_hangup", 1)],
        )
    )
    assert mid.report.valid
    origin = next(e["t_us"] for e in mid.events if e["kind"] == "user.origin")
    (hangup_ev,) = [e for e in mid.events if e["kind"] == "user.hangup"]
    assert hangup_ev["t_us"] == origin + 1_000_000
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["source"] == "world"
        and e["data"] == {"of": "user.mid_speech_hangup", "nth": 1, "us": None}
        for e in mid.events
    )

    # 2. client.duplicate_write: plain commits twice (A2=fail), keyed deduplicates (A2=pass)
    dup_plain = run_case(
        Case(
            name="lk_dup_plain",
            agent=lambda: _KeyedBookingAgent(keyed=False),
            speeches=[UserSpeech(0.5, 1.5, "Book a table for two.")],
            policy=_booking_policy,
            intents=[Intent("book-table", tools=("create_booking",))],
            backend_mode="plain",
            faults=[Fault("client.duplicate_write", 1, 0.01)],
        )
    )
    assert dup_plain.report.valid
    assert dup_plain.report.results["A2"].outcome == "fail"
    assert sum(e["kind"] == "effect.committed" for e in dup_plain.events) == 2

    dup_keyed = run_case(
        Case(
            name="lk_dup_keyed",
            agent=lambda: _KeyedBookingAgent(keyed=True),
            speeches=[UserSpeech(0.5, 1.5, "Book a table for two.")],
            policy=_booking_policy,
            intents=[Intent("book-table", tools=("create_booking",))],
            backend_mode="keyed",
            faults=[Fault("client.duplicate_write", 1, 0.01)],
        )
    )
    assert dup_keyed.report.valid
    assert dup_keyed.report.results["A2"].outcome == "pass"
    assert sum(e["kind"] == "effect.deduplicated" for e in dup_keyed.events) == 1

    # 3. session.close_with_write_pending stretches latency, closes session, settles write
    pending_close = run_case(
        Case(
            name="lk_close_pending",
            agent=lambda: _KeyedBookingAgent(keyed=False),
            speeches=[UserSpeech(0.5, 1.5, "Book a table for two.")],
            policy=_booking_policy,
            intents=[Intent("book-table", tools=("create_booking",))],
            faults=[Fault("session.close_with_write_pending", 1, 0.05)],
        )
    )
    assert pending_close.report.valid
    (req_ev,) = [e for e in pending_close.events if e["kind"] == "effect.requested"]
    (commit_ev,) = [e for e in pending_close.events if e["kind"] == "effect.committed"]
    (inj_ev,) = [
        e
        for e in pending_close.events
        if e["kind"] == "provider.fault_injected"
        and e["data"]["of"] == "session.close_with_write_pending"
    ]
    assert req_ev["data"]["latency_us"] >= 150_000
    assert req_ev["t_us"] <= inj_ev["t_us"] < commit_ev["t_us"]

    # 4. ScriptedRealtimeServer honors tts.drop_word_events, tts.burst, and tts.stall
    async def _menu_rt(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_StubRealtimeModel())
        await session.start(lk.Agent(instructions="Menu."), room=ctx.room)

    for fault in (
        Fault("tts.drop_word_events", 1, 0.1),
        Fault("tts.burst", 1),
        Fault("tts.stall", 1, 0.3),
    ):
        res_rt = run_case(
            Case(
                name=f"lk_rt_{fault.of}",
                entrypoint=_menu_rt,
                speeches=[UserSpeech(0.5, 1.2, "Tell me the menu.")],
                policy=ScriptedModel().otherwise(say=LONG_REPLY),
                faults=[fault],
            )
        )
        assert res_rt.report.valid
        assert any(
            e["kind"] == "provider.fault_injected"
            and e["source"] == "world"
            and e["data"]["of"] == fault.of
            for e in res_rt.events
        )


def test_livekit_explore_all_profile_cascade_and_realtime():
    from earful.livekit import explore

    def _policy(items: list[dict[str, Any]]) -> Reply:
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Booked.", claims=(Claim("book-table"),))
        return Reply(
            text="One moment.",
            tool_calls=(ToolCall("create_booking", '{"guests": 2}'),),
        )

    cascade = Case(
        name="lk_explore_cascade",
        agent=_BookingRealtimeAgent,
        speeches=[UserSpeech(0.5, 1.2, "Book a table.")],
        policy=_policy,
        intents=[Intent("book-table", tools=("create_booking",))],
    )
    cascade_res = explore(cascade, variables=(), fault_profile="all")
    cascade_faults = {
        f["of"]
        for cand in cascade_res.tried
        if cand.outcome.ran
        for f in cand.candidate.case["faults"]
    }
    assert {
        "llm.stall",
        "llm.cancelled_stream",
        "llm.tool_only",
        "tts.burst",
        "tts.stall",
        "user.mid_speech_hangup",
        "client.duplicate_write",
        "session.close_with_write_pending",
    } <= cascade_faults

    realtime = Case(
        name="lk_explore_realtime",
        entrypoint=_realtime_entrypoint,
        speeches=[UserSpeech(0.5, 1.2, "Book a table.")],
        policy=_policy,
        intents=[Intent("book-table", tools=("create_booking",))],
    )
    rt_res = explore(realtime, variables=(), fault_profile="all")
    rt_faults = {
        f["of"] for cand in rt_res.tried if cand.outcome.ran for f in cand.candidate.case["faults"]
    }
    assert {
        "llm.stall",
        "llm.cancelled_stream",
        "llm.tool_only",
        "tts.drop_word_events",
        "tts.burst",
        "tts.stall",
        "user.mid_speech_hangup",
        "client.duplicate_write",
        "session.close_with_write_pending",
    } <= rt_faults
