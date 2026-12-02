"""Pre-Phase 7 hardening regression tests for LiveKit (Bugs #1, #2, #3, #5, #6, #14)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit import rtc

from earful.core.ledger import Ledger
from earful.core.search import CaseRefused
from earful.livekit import (
    Case,
    Fault,
    Intent,
    Reply,
    ScriptedModel,
    UserSpeech,
    run_case,
)
from earful.livekit import scenario as lk_scenario
from earful.livekit.sink import ClockedSink
from earful.scripted.clock import run_virtual
from earful.scripted.voice import StampTable, encode


class _FakeRealtimeModel(lk.llm.RealtimeModel):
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
        raise AssertionError("real realtime session must not be opened")

    async def aclose(self) -> None:
        pass


def test_livekit_entrypoint_failure_closes_transcript_synchronizer_tasks(monkeypatch):
    import gc
    import sys
    import traceback

    from earful.scripted import ceilings

    unraisables: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: unraisables.append(u))

    # Bug #1: CaseRefused or entrypoint exception during startup must not leak sync tasks.
    async def bad_entrypoint(ctx: Any) -> None:
        await ctx.connect()
        raise RuntimeError("startup exploded")

    try:
        run_case(
            Case(
                name="lk_entry_boom",
                entrypoint=bad_entrypoint,
                speeches=[UserSpeech(0.5, 1.0, "Hello.")],
                policy=ScriptedModel().otherwise(say="Hi."),
            )
        )
    except RuntimeError as exc:
        assert "startup exploded" in str(exc)
        traceback.clear_frames(exc.__traceback__)
    else:
        raise AssertionError("expected RuntimeError")

    async def never_starts(ctx: Any) -> None:
        await ctx.connect()
        # Creates a realtime session (which instantiates rt_sync) and returns without start().
        lk.AgentSession(llm=_FakeRealtimeModel())

    try:
        run_case(
            Case(
                name="lk_rt_no_start",
                entrypoint=never_starts,
                speeches=[UserSpeech(0.5, 1.0, "Hello.")],
                policy=ScriptedModel().otherwise(say="Hi."),
            )
        )
    except CaseRefused as exc:
        assert "without calling AgentSession.start" in str(exc)
        traceback.clear_frames(exc.__traceback__)
    else:
        raise AssertionError("expected CaseRefused")

    # Direct agent= refusal after await witness_agent_tools (e.g. unknown intent tool in _header)
    # also closes kit.sync via AsyncExitStack so cyclic GC never fires unraisable channel errors.
    def _run_refused() -> None:
        try:
            run_case(
                Case(
                    name="lk_bad_intent_tool",
                    agent=lambda: lk.Agent(instructions="Hi."),
                    speeches=[UserSpeech(0.5, 1.0, "Hello.")],
                    policy=ScriptedModel().otherwise(say="Hi."),
                    intents=[Intent("book", tools=("missing_tool",))],
                )
            )
        except ValueError as exc:
            assert "missing_tool" in str(exc)
            traceback.clear_frames(exc.__traceback__)
        else:
            raise AssertionError("expected ValueError")

    _run_refused()

    # Mid-run exception during disconnect/aclose (after audio frames started a SegmentSynchronizer)
    # skips ports.close(), so AsyncExitStack must still close kit.sync cleanly.
    orig_aclose = lk.AgentSession.aclose
    calls = 0

    async def _fail_first_close(session: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("close boom")
        await orig_aclose(session)

    def _run_crash() -> None:
        with monkeypatch.context() as mp:
            mp.setattr(lk.AgentSession, "aclose", _fail_first_close)
            try:
                run_case(
                    Case(
                        name="lk_mid_crash",
                        agent=lambda: lk.Agent(instructions="Hi."),
                        scripted_turns=True,
                        speeches=[UserSpeech(0.5, 1.0, "Hello.")],
                        policy=ScriptedModel().otherwise(say="Welcome to our restaurant tonight."),
                        hangup=2.2,
                    )
                )
            except RuntimeError as exc:
                assert "close boom" in str(exc)
                traceback.clear_frames(exc.__traceback__)
            else:
                raise AssertionError("expected RuntimeError")

    _run_crash()
    ceilings._KEPT.clear()
    gc.collect()
    assert not unraisables


def test_livekit_realtime_trailing_noise_interims_reconnect_and_timing_faults():
    # Bugs #2, #3, #5, #6a: trailing noise merged into VAD segment still responds,
    # user.transcript_interim is recorded, reconnect_delay <= ttfb is not absorbed,
    # and max(ttfb, ttft), duration_us, incomplete, and empty-reply llm.stall are honored.
    async def rt_entry(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_FakeRealtimeModel())
        await session.start(lk.Agent(instructions="Helpful host."), room=ctx.room)

    # 1. Trailing noise merged into segment + user.transcript_interim + max(ttft, ttfb) + duration.
    res = run_case(
        Case(
            name="lk_rt_trailing_noise",
            entrypoint=rt_entry,
            speeches=[
                UserSpeech(0.5, 1.1, "Book a table for two."),
                UserSpeech(1.3, 1.4, ""),  # within 500 ms vad_min_silence -> merges into segment
            ],
            policy=lambda _items: Reply(text="All set.", ttft=0.5, duration=0.8),
            tts_ttfb=0.2,
        )
    )
    assert res.report.valid
    assert any(e["kind"] == "user.transcript_interim" for e in res.events)
    resps = [e for e in res.events if e["kind"] == "llm.response"]
    assert len(resps) == 1
    req_t = next(e["t_us"] for e in res.events if e["kind"] == "llm.request")
    play_t = next(e["t_us"] for e in res.events if e["kind"] == "playout.started")
    fin_t = next(e["t_us"] for e in res.events if e["kind"] == "playout.finished")
    # ttft (0.5 s) > tts_ttfb (0.2 s), so first audio must respect max(ttfb, ttft) = 0.5 s,
    # and the audio stream stays open at least through duration_us (0.8 s).
    assert play_t - req_t >= 500_000
    assert fin_t - req_t >= 800_000

    # 2. Empty reply still executes llm.stall.
    stalled = run_case(
        Case(
            name="lk_rt_empty_stall",
            entrypoint=rt_entry,
            speeches=[UserSpeech(0.5, 1.0, "Hello.")],
            policy=lambda _items: Reply(text="", ttft=0.1, duration=0.1),
            faults=[Fault("llm.stall", 1, 0.4)],
        )
    )
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "llm.stall"
        for e in stalled.events
    )
    assert stalled.events[-1]["data"].get("unapplied", []) == []

    # 3. reconnect_delay (0.15 s) <= tts_ttfb (0.4 s) is NOT absorbed by VoicePacer.
    def _barge_case(with_reconnect: bool) -> Case:
        return Case(
            name="lk_rt_reconnect",
            entrypoint=rt_entry,
            speeches=[
                UserSpeech(0.5, 1.0, "Tell me the specials."),
                UserSpeech(2.2, 2.8, "Stop now."),
            ],
            policy=ScriptedModel().otherwise(
                say="Today we have tomato soup and roasted chicken with garlic herbs."
            ),
            tts_ttfb=0.4,
            faults=[Fault("tts.reconnect_delay", 1, 0.15)] if with_reconnect else [],
        )

    base_r = run_case(_barge_case(False))
    delayed_r = run_case(_barge_case(True))
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "tts.reconnect_delay"
        for e in delayed_r.events
    )
    base_starts = [e["t_us"] for e in base_r.events if e["kind"] == "playout.started"]
    del_starts = [e["t_us"] for e in delayed_r.events if e["kind"] == "playout.started"]
    assert len(base_starts) >= 2 and len(del_starts) >= 2
    assert del_starts[0] == base_starts[0]
    assert del_starts[1] - base_starts[1] >= 140_000


def test_livekit_realtime_supplied_audio_and_cancelled_handle_leaves_no_phantom():
    # Bug #6c: LiveKit Realtime wires supplied audio finalizer + watch_session_say, and a
    # cancelled uniterated session.say(..., audio=...) handle creates no unrecorded utterance ID.
    def _silent_frames(n: int) -> AsyncIterator[rtc.AudioFrame]:
        async def _gen() -> AsyncIterator[rtc.AudioFrame]:
            pcm = b"\x00\x00" * 480
            for _ in range(n):
                yield rtc.AudioFrame(
                    data=pcm, sample_rate=24_000, num_channels=1, samples_per_channel=480
                )
                await asyncio.sleep(0.02)

        return _gen()

    class _RealtimeSuppliedAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Helpful host.")

        async def on_enter(self) -> None:
            # 1. Start a supplied-audio say and cancel it before iteration.
            cancelled = self.session.say("Never spoken.", audio=_silent_frames(5))
            cancelled.interrupt()
            # 2. Speak a real supplied-audio greeting.
            self.session.say("Welcome aboard.", audio=_silent_frames(6))

    async def rt_entry(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_FakeRealtimeModel())
        await session.start(_RealtimeSuppliedAgent(), room=ctx.room)

    res = run_case(
        Case(
            name="lk_rt_supplied",
            entrypoint=rt_entry,
            speeches=[UserSpeech(1.5, 2.0, "Thanks.")],
            policy=ScriptedModel().otherwise(say="You are welcome."),
        )
    )
    assert res.report.valid, res.report.invalid
    synth = [e["data"] for e in res.events if e["kind"] == "tts.synthesized"]
    supplied = [s for s in synth if s.get("supplied_audio")]
    assert len(supplied) == 1
    assert supplied[0]["text"] == "Welcome aboard."
    # Utterance numbers across supplied audio and realtime model are strictly unique.
    utts = [s["utterance"] for s in synth]
    assert len(utts) == len(set(utts))


def test_sink_real_clock_timer_race_guard_and_case_tts_synthesis_rate_roundtrip():
    # Bug #14b: ClockedSink settles a due exhaustion timer race without counting an underrun,
    # while a genuine underrun (no pending finish handle) still increments underruns.
    async def _run_sink_race() -> tuple[int, int]:
        now = 0
        ledger = Ledger(lambda: now, run="sink-race")
        table = StampTable(sample_rate=24_000)
        s1 = table.add(1, 0, "hello", 2400)
        s2 = table.add(1, 1, "world", 2400)
        sink = ClockedSink(ledger, table)
        f1 = rtc.AudioFrame(
            data=encode(s1, 2400).tobytes(),
            sample_rate=24_000,
            num_channels=1,
            samples_per_channel=2400,
        )
        f2 = rtc.AudioFrame(
            data=encode(s2, 2400).tobytes(),
            sample_rate=24_000,
            num_channels=1,
            samples_per_channel=2400,
        )
        await sink.capture_frame(f1)  # pushes 100_000 us, schedules _finish_handle
        # Advance clock past pushed_us WITHOUT letting the loop run _finish_handle (timer race).
        now = 120_000
        await sink.capture_frame(f2)
        after_race = sink.underruns

        # Now cancel _finish_handle to simulate a true underrun with no pending timer.
        sink._cancel_finish()
        now = 350_000
        await sink.capture_frame(f2)
        after_true_underrun = sink.underruns
        sink._cancel_finish()
        return after_race, after_true_underrun

    after_race, after_true = run_virtual(_run_sink_race)
    assert after_race == 0
    assert after_true == 1

    # Bug #14c: tts_synthesis_rate round-trips when non-default, omitted when default 2.0,
    # and Scenario.of(case) copies participant_attributes without aliasing.
    default_case = Case(
        name="lk_rate",
        agent=lambda: lk.Agent(instructions="Hi."),
        speeches=[UserSpeech(0.5, 1.0, "Hello.")],
        policy=ScriptedModel().otherwise(say="Hi."),
        participant_attributes={"tier": "gold"},
    )
    default_data = lk_scenario.describe(default_case, lk_scenario.INLINE)
    assert "tts_synthesis_rate" not in default_data["settings"]

    custom_case = Case(
        name="lk_rate_custom",
        agent=lambda: lk.Agent(instructions="Hi."),
        speeches=[UserSpeech(0.5, 1.0, "Hello.")],
        policy=ScriptedModel().otherwise(say="Hi."),
        tts_synthesis_rate=3.5,
    )
    custom_data = lk_scenario.describe(custom_case, lk_scenario.INLINE)
    assert custom_data["settings"]["tts_synthesis_rate"] == 3.5
    rebuilt = lk_scenario.build(custom_data, make=lambda: default_case)
    assert rebuilt.tts_synthesis_rate == 3.5

    scen = lk_scenario.Scenario.of(default_case)
    copied = scen.make()
    copied.participant_attributes["tier"] = "mutated"
    assert default_case.participant_attributes["tier"] == "gold"
