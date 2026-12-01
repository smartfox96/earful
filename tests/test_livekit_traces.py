"""LiveKit adapter equivalence tests against canonical real-provider traces."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit import rtc
from livekit.agents import llm as lk_llm
from livekit.agents import stt as lk_stt
from livekit.agents import vad as lk_vad
from provider_traces import (
    CHAT_COMPLETIONS_LLM_TRACE,
    OPENAI_GA_REALTIME_TRACE,
    SILERO_VAD_TRACE,
    STREAMING_STT_TRACE,
    STREAMING_TTS_TRACE,
    assert_usage_consistent,
)

from earful.core.ledger import Ledger
from earful.core.timebase import to_us
from earful.livekit import (
    Case,
    Claim,
    Intent,
    Reply,
    ToolCall,
    UserSpeech,
    effect,
    providers,
    run_case,
    seams,
    user,
)
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.model import Replies
from earful.scripted.timing import WorldOrigin


def test_livekit_vad_stt_llm_tts_match_canonical_traces():
    # 1. Silero VAD trace: sub-threshold burst ignored, 50 ms frame-step inference ticks
    vad_trace = SILERO_VAD_TRACE
    vad_speeches = [UserSpeech(s, e, text) for s, e, text in vad_trace.speeches]

    async def _run_vad():
        ledger = Ledger(now_us, run="lk-vad-trace")
        origin = WorldOrigin(ledger)
        origin.mark("microphone", 0)
        vad = user.ScriptedVAD(
            ledger,
            vad_speeches,
            origin,
            min_speech_duration=vad_trace.min_speech_us / 1_000_000,
            min_silence_duration=vad_trace.min_silence_us / 1_000_000,
        )
        stream = vad.stream()
        frame = rtc.AudioFrame(
            data=b"\x01\x00" * 1200,
            sample_rate=24_000,
            num_channels=1,
            samples_per_channel=1200,
        )

        async def _feed() -> None:
            for _ in range(30):
                stream.push_frame(frame)
                await asyncio.sleep(0.05)
            stream.end_input()

        feeder = asyncio.create_task(_feed())
        got = []
        async for ev in stream:
            got.append((ev.type, now_us(), ev.speaking))
            if ev.type == lk_vad.VADEventType.END_OF_SPEECH:
                break
        feeder.cancel()
        await stream.aclose()
        return got

    vad_events = run_virtual(_run_vad)
    starts = [t for kind, t, _ in vad_events if kind == lk_vad.VADEventType.START_OF_SPEECH]
    ends = [t for kind, t, _ in vad_events if kind == lk_vad.VADEventType.END_OF_SPEECH]
    ticks = tuple(
        t for kind, t, spk in vad_events if kind == lk_vad.VADEventType.INFERENCE_DONE and spk
    )
    assert starts == [vad_trace.expected_start_us]
    assert ends == [vad_trace.expected_end_us]
    assert ticks == vad_trace.expected_speaking_ticks_us

    # 2. Streaming STT trace: chronological progressive interims before final
    stt_trace = STREAMING_STT_TRACE
    stt_speech = UserSpeech(
        stt_trace.speech_start,
        stt_trace.speech_end,
        stt_trace.transcript,
        stt_delay=stt_trace.stt_delay,
    )

    async def _run_stt():
        ledger = Ledger(now_us, run="lk-stt-trace")
        origin = WorldOrigin(ledger)
        origin.mark("microphone", 0)
        stt = user.ScriptedSTT(ledger, [stt_speech], origin)
        stream = stt.stream()
        stt.begin()

        async def _feed() -> None:
            for i in range(40):
                frame = rtc.AudioFrame(
                    data=b"\x01\x00" * 1200,
                    sample_rate=24_000,
                    num_channels=1,
                    samples_per_channel=1200,
                    userdata={user.STAMP: i * 50_000},
                )
                stream.push_frame(frame)
                await asyncio.sleep(0.05)
            stream.end_input()

        feeder = asyncio.create_task(_feed())
        got = []
        async for ev in stream:
            got.append((ev.type, now_us(), ev.alternatives[0].text))
            if ev.type == lk_stt.SpeechEventType.FINAL_TRANSCRIPT:
                break
        feeder.cancel()
        await stream.aclose()
        await stt.aclose()
        return got

    stt_events = run_virtual(_run_stt)
    assert [t for _, t, _ in stt_events] == sorted(t for _, t, _ in stt_events)
    interims = [
        (t, txt) for kind, t, txt in stt_events if kind == lk_stt.SpeechEventType.INTERIM_TRANSCRIPT
    ]
    finals = [
        (t, txt) for kind, t, txt in stt_events if kind == lk_stt.SpeechEventType.FINAL_TRANSCRIPT
    ]
    assert tuple(txt for _, txt in interims) == stt_trace.expected_interims
    assert all(stt_speech.start_us < t < stt_speech.end_us for t, _ in interims)
    assert finals == [(stt_trace.expected_final_us, stt_trace.transcript)]

    # 3. Chat Completions LLM trace: text deltas + tool call + CompletionUsage
    llm_trace = CHAT_COMPLETIONS_LLM_TRACE

    async def _run_llm():
        ledger = Ledger(now_us, run="lk-llm-trace")
        model = providers.ScriptedLLM(
            ledger,
            lambda _items: Reply(
                text=llm_trace.text,
                tool_calls=(ToolCall(llm_trace.tool_name, llm_trace.tool_args),),
                ttft=llm_trace.ttft,
                duration=llm_trace.duration,
            ),
            [],
        )
        ctx = lk_llm.ChatContext()
        ctx.add_message(role="user", content="Can we book for two tonight?")
        chunks = []
        async with model.chat(chat_ctx=ctx) as stream:
            async for chunk in stream:
                chunks.append(chunk)
        return chunks, ledger.events

    chunks, llm_ledger = run_virtual(_run_llm)
    text_out = "".join(c.delta.content for c in chunks if c.delta and c.delta.content)
    tool_calls = [tc for c in chunks if c.delta for tc in (c.delta.tool_calls or ())]
    usages = [c.usage for c in chunks if c.usage is not None]
    assert text_out == llm_trace.text
    assert len(tool_calls) == 1 and tool_calls[0].name == llm_trace.tool_name
    assert len(usages) == 1
    assert_usage_consistent(
        {
            "prompt_tokens": usages[0].prompt_tokens,
            "completion_tokens": usages[0].completion_tokens,
            "total_tokens": usages[0].total_tokens,
        }
    )
    resp_ev = next(e for e in llm_ledger if e["kind"] == "llm.response")
    assert_usage_consistent(resp_ev["data"]["usage"])

    # 4. Streaming TTS trace: 20 ms chunks paced at synthesis_rate starting at ttfb
    tts_trace = STREAMING_TTS_TRACE

    async def _run_tts():
        ledger = Ledger(now_us, run="lk-tts-trace")
        tts = providers.StampedTTS(
            ledger,
            Replies(),
            seconds_per_letter=tts_trace.seconds_per_letter,
            ttfb=tts_trace.ttfb,
            ttfb_us={},
            synthesis_rate=tts_trace.synthesis_rate,
        )
        frames = []
        async with tts.synthesize(tts_trace.text) as stream:
            async for ev in stream:
                frames.append((now_us(), ev.frame.samples_per_channel))
        return frames

    frames = run_virtual(_run_tts)
    assert frames
    assert frames[0][0] == to_us(tts_trace.ttfb)
    assert frames[-1][0] > frames[0][0]
    assert sum(samples for _, samples in frames) > 0


def test_livekit_realtime_matches_canonical_trace():
    class _TraceRealtimeModel(lk_llm.RealtimeModel):
        def __init__(self) -> None:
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

        def session(self, *, turn_detection_disabled: bool = False) -> Any:
            raise AssertionError("must stay in memory")

        async def aclose(self) -> None:
            pass

    class _Agent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Book tables.")

        @lk.function_tool
        async def create_booking(self, guests: int) -> str:
            """Book a table.

            Args:
                guests: Number of guests
            """
            receipt = await effect("book-table", {"guests": guests})
            return f"Booked {receipt}."

    async def _entry(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(llm=_TraceRealtimeModel())
        await session.start(_Agent(), room=ctx.room)

    def _policy(items: list[dict[str, Any]]) -> Reply:
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(
                text="Your table for two is booked and we have plenty of wine options tonight.",
                claims=(Claim("book-table"),),
            )
        return Reply(
            text="One moment.",
            tool_calls=(ToolCall("create_booking", '{"guests": 2}'),),
        )

    res = run_case(
        Case(
            name="lk_rt_trace",
            entrypoint=_entry,
            speeches=[
                UserSpeech(0.5, 1.2, "Book a table for two."),
                UserSpeech(3.3, 4.0, "Thanks, bye."),
            ],
            policy=_policy,
            intents=[Intent("book-table", tools=("create_booking",))],
            min_interruption_duration=0.05,
        )
    )
    assert res.report.valid
    resps = [e["data"] for e in res.events if e["kind"] == "llm.response"]
    assert len(resps) >= 2
    for r in resps:
        assert_usage_consistent(r["usage"])
    assert any(e["kind"] == "tool.returned" for e in res.events)
    assert any(e["kind"] == "realtime.truncated" for e in res.events)
    assert OPENAI_GA_REALTIME_TRACE.barge_in_client_event == "conversation.item.truncate"
    assert res.report.results["A2"].outcome == "pass"
    assert res.report.results["A3"].outcome == "pass"
