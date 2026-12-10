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

    def __init__(self, model: str = "gpt-realtime-test", *, turn_detection: Any = None) -> None:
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
        self.turn_detection = turn_detection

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


def test_livekit_realtime_rt1_chat_ctx_removal_and_rt2_state_on_emit():
    from earful import ContextPolicy

    class _PruningAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Summarize and prune prior user messages.")

        @lk.function_tool
        async def prune_old(self) -> str:
            """Prune the earliest user message after summarizing."""
            kept = []
            dropped = False
            for item in self.chat_ctx.items:
                if not dropped and isinstance(item, lk_llm.ChatMessage) and item.role == "user":
                    dropped = True
                    continue
                kept.append(item)
            await self.update_chat_ctx(lk_llm.ChatContext(kept))
            return "Pruned."

    async def _prune_entry(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_StubRealtimeModel())
        await session.start(_PruningAgent(), room=ctx.room)

    def _prune_policy(items: list[dict[str, Any]]) -> Reply:
        users = [
            i.get("text", "") for i in items if i["type"] == "message" and i.get("role") == "user"
        ]
        if any(i["type"] == "function_call_output" for i in items):
            assert "First secret." not in users
            return Reply(text="Done pruning.")
        if any("Second turn." in u for u in users):
            return Reply(text="Pruning now.", tool_calls=(ToolCall("prune_old", "{}"),))
        return Reply(text="Noted.")

    pruned_res = run_case(
        Case(
            name="lk_rt1_prune",
            entrypoint=_prune_entry,
            speeches=[
                UserSpeech(0.5, 1.1, "First secret."),
                UserSpeech(2.5, 3.1, "Second turn."),
            ],
            policy=_prune_policy,
            context_policy=ContextPolicy(window="sliding", min_kept_turns=1),
        )
    )
    assert pruned_res.report.valid
    reqs = [e for e in pruned_res.events if e["kind"] == "llm.request"]
    assert len(reqs) == 3
    final_req_users = [
        i.get("text")
        for i in reqs[-1]["data"]["items"]
        if i["type"] == "message" and i.get("role") == "user"
    ]
    assert "First secret." not in final_req_users

    # RT2: barge-in during ttft before any token/audio/tool call leaves zero phantom items
    async def _barge_entry(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_StubRealtimeModel())
        await session.start(_BookingRealtimeAgent(), room=ctx.room)

    def _ttft_barge_policy(items: list[dict[str, Any]]) -> Reply:
        last_user = next(
            (
                i.get("text", "")
                for i in reversed(items)
                if i["type"] == "message" and i.get("role") == "user"
            ),
            "",
        )
        if "Wait" in last_user:
            assert not any(
                i["type"] == "message" and i.get("role") == "assistant" for i in items
            ), f"phantom assistant item leaked before emit: {items}"
            assert not any(i["type"] == "function_call" for i in items), (
                f"phantom function_call leaked before emit: {items}"
            )
            return Reply(text="Cancelled cleanly.")
        return Reply(
            text="Never emitted.",
            tool_calls=(ToolCall("create_booking", '{"guests": 2}'),),
            ttft=0.9,
            duration=1.2,
        )

    rt2_res = run_case(
        Case(
            name="lk_rt2_ttft_barge",
            entrypoint=_barge_entry,
            speeches=[
                UserSpeech(0.5, 1.0, "Book two."),
                UserSpeech(1.7, 2.2, "Wait cancel that."),
            ],
            policy=_ttft_barge_policy,
            min_interruption_duration=0.05,
        )
    )
    assert rt2_res.report.valid
    assert sum(e["kind"] == "effect.committed" for e in rt2_res.events) == 0


def test_livekit_realtime_rt4_rt5_and_semantic_vad():
    from earful.core.search.space import provider_fault_specs

    async def _entry_low_sem(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(
            llm=_StubRealtimeModel(turn_detection={"type": "semantic_vad", "eagerness": "low"})
        )
        await session.start(lk.Agent(instructions="Listen patiently."), room=ctx.room)

    # RT4 (sub-threshold 20 ms blip ignored) + RT5 (slow stt_delay across open speech 2)
    async def _entry_default(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_StubRealtimeModel())
        await session.start(lk.Agent(instructions="Listen."), room=ctx.room)

    rt45 = run_case(
        Case(
            name="lk_rt4_rt5",
            entrypoint=_entry_default,
            speeches=[
                UserSpeech(0.10, 0.12, "blip"),  # 20 ms < 50 ms vad_min_speech -> ignored
                UserSpeech(0.50, 1.00, "First part", stt_delay=1.1),  # final arrives at 2.1s!
                UserSpeech(1.80, 2.50, "and second part."),  # VAD open 1.85..3.00s
            ],
            policy=ScriptedModel().otherwise(say="Got both parts."),
        )
    )
    assert rt45.report.valid
    finals = [e["data"]["text"] for e in rt45.events if e["kind"] == "user.transcript_final"]
    assert finals == ["First part", "and second part."]
    reqs = [e for e in rt45.events if e["kind"] == "llm.request"]
    assert len(reqs) == 1, f"expected slow final not to fire mid-speech, got {len(reqs)} requests"

    # Semantic VAD ("low" eagerness): 680 ms on complete clause vs 2,450 ms on incomplete clause
    sem_res = run_case(
        Case(
            name="lk_semantic_vad_low",
            entrypoint=_entry_low_sem,
            speeches=[
                UserSpeech(0.50, 1.00, "Hello."),
                UserSpeech(3.50, 4.00, "I need a table and"),
            ],
            policy=ScriptedModel().otherwise(say="Okay."),
        )
    )
    assert sem_res.report.valid
    assert sem_res.report.results["L1"].outcome == "pass"
    origin_us = next(e["t_us"] for e in sem_res.events if e["kind"] == "user.origin")
    vad_ends = [e["t_us"] - origin_us for e in sem_res.events if e["kind"] == "user.vad_end"]
    assert vad_ends == [1_680_000, 6_450_000]
    raw_case = {"speeches": [{"start_us": 500_000, "end_us": 1_000_000}]}
    specs = {
        of: us
        for of, _nth, us in provider_fault_specs(
            raw_case, sem_res.events, ("turn.early_eou", "turn.late_eou")
        )
    }
    assert specs["turn.early_eou"] == 180_000
    assert specs["turn.late_eou"] == 7_320_000
