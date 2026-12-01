"""Framework-free provider-trace equivalence tests against canonical wire fixtures."""

from __future__ import annotations

import base64
import itertools

from provider_traces import (
    CHAT_COMPLETIONS_LLM_TRACE,
    OPENAI_GA_REALTIME_TRACE,
    SILERO_VAD_TRACE,
    STREAMING_STT_TRACE,
    STREAMING_TTS_TRACE,
    assert_usage_consistent,
    is_subsequence,
)

from earful.core.ledger import Ledger
from earful.core.timebase import to_us
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.model import Reply, ToolCall
from earful.scripted.parties.model import ToolSpec, prepare_reply, validate_tool_calls
from earful.scripted.parties.realtime import ScriptedRealtimeServer
from earful.scripted.parties.stt import transcripts
from earful.scripted.parties.user import UserSpeech
from earful.scripted.parties.vad import detections
from earful.scripted.parties.voice import VoicePacer
from earful.scripted.timing import WorldOrigin


def test_silero_vad_trace_equivalence():
    trace = SILERO_VAD_TRACE
    speeches = [UserSpeech(s, e, text) for s, e, text in trace.speeches]
    dets = list(detections(speeches, trace.min_speech_us, trace.min_silence_us))
    assert tuple(d.kind for d in dets) == trace.expected_kinds
    assert dets[0].at_us == trace.expected_start_us
    assert dets[1].at_us == trace.expected_end_us
    assert dets[0].speech == 1  # sub-threshold speech 0 was ignored

    with_ticks = list(detections(speeches, trace.min_speech_us, trace.min_silence_us, ticks=True))
    speaking_ticks = tuple(d.at_us for d in with_ticks if d.kind == "inference")
    assert speaking_ticks == trace.expected_speaking_ticks_us
    assert all(b - a == trace.step_us for a, b in itertools.pairwise(speaking_ticks))


def test_streaming_stt_trace_equivalence():
    trace = STREAMING_STT_TRACE
    speech = UserSpeech(
        trace.speech_start, trace.speech_end, trace.transcript, stt_delay=trace.stt_delay
    )
    events = list(transcripts([speech], chronological=True))
    times = [ev.at_us for ev in events]
    assert times == sorted(times)
    interims = [ev for ev in events if not ev.final]
    finals = [ev for ev in events if ev.final]
    assert tuple(ev.text for ev in interims) == trace.expected_interims
    assert all(speech.start_us < ev.at_us < speech.end_us for ev in interims)
    assert len(finals) == 1
    assert finals[0].text == trace.transcript
    assert finals[0].at_us == trace.expected_final_us


def test_chat_completions_llm_trace_equivalence():
    trace = CHAT_COMPLETIONS_LLM_TRACE
    tc = ToolCall(trace.tool_name, trace.tool_args, call_id="call-1-1")
    reply = Reply(
        text=trace.text,
        tool_calls=(tc,),
        ttft=trace.ttft,
        duration=trace.duration,
    )
    items = [{"type": "message", "role": "user", "text": "Can we book for two tonight?"}]
    offered = {
        trace.tool_name: ToolSpec(
            name=trace.tool_name,
            properties=frozenset({"guests"}),
            required=frozenset({"guests"}),
        )
    }
    errors = validate_tool_calls(
        [tc],
        offered=offered,
        offer_owner="agent",
        tool_choice="auto",
        parallel_tool_calls=True,
    )
    assert errors == []
    prepared = prepare_reply(
        1,
        reply,
        [tc],
        [],
        items,
        ttft={},
        durations={},
    )
    assert prepared.text == trace.text
    assert len(prepared.tool_calls) == 1 and prepared.tool_calls[0].name == trace.tool_name
    assert set(trace.expected_usage_keys) <= set(prepared.usage)
    assert_usage_consistent(prepared.usage)

    # tool_choice="none" rejects tool calls just like Chat Completions
    refused = validate_tool_calls(
        [tc],
        offered=offered,
        offer_owner="agent",
        tool_choice="none",
    )
    assert any("tool_choice='none'" in err for err in refused)


def test_streaming_tts_trace_equivalence():
    trace = STREAMING_TTS_TRACE
    total_samples = trace.chunk_samples * 5
    pcm = b"\x01\x00" * total_samples

    async def _run():
        pacer = VoicePacer(
            t0_us=0,
            ttfb_us=to_us(trace.ttfb),
            sample_rate=trace.sample_rate,
            rate=trace.synthesis_rate,
        )
        out = []
        async for piece in pacer.chunks(pcm, lambda _of, _us: None):
            out.append((now_us(), len(piece)))
        return out

    chunks = run_virtual(_run)
    assert len(chunks) == 5
    assert all(size == trace.chunk_bytes for _, size in chunks)
    step = round(trace.chunk_ms * 1000 / trace.synthesis_rate)
    expected_times = [to_us(trace.ttfb) + i * step for i in range(5)]
    assert [t for t, _ in chunks] == expected_times


def test_openai_ga_realtime_wire_trace_equivalence():
    trace = OPENAI_GA_REALTIME_TRACE
    speeches = [UserSpeech(0.5, 1.2, "Book a table for two.", stt_delay=0.6)]

    async def _run():
        ledger = Ledger(now_us, run="trace-rt")
        origin = WorldOrigin(ledger)
        server = ScriptedRealtimeServer(
            ledger,
            lambda _items: Reply(
                text="One moment.",
                tool_calls=(ToolCall("create_booking", '{"guests": 2}'),),
            ),
            [],
            speeches,
            origin,
            tts_synthesis_rate=STREAMING_TTS_TRACE.synthesis_rate,
        )
        timeline_kinds: list[str] = []
        for ev in server.timeline():
            if ev.kind == "vad_start":
                timeline_kinds.append("input_audio_buffer.speech_started")
            elif ev.kind == "interim":
                timeline_kinds.append("conversation.item.input_audio_transcription.delta")
            elif ev.kind == "vad_end":
                timeline_kinds.append("input_audio_buffer.speech_stopped")
            elif ev.kind == "final":
                timeline_kinds.append("conversation.item.input_audio_transcription.completed")

        server.record_user_speech(0, speeches[0].transcript)
        resp = server.prepare_response()
        wire_events = []
        async for msg in server.stream_openai_events(resp):
            wire_events.append(msg)
        return timeline_kinds, wire_events

    timeline_kinds, wire_events = run_virtual(_run)
    assert is_subsequence(trace.input_events, timeline_kinds)
    wire_types = [e["type"] for e in wire_events]
    assert is_subsequence(trace.response_with_tool_events, wire_types)

    audio_deltas = [e for e in wire_events if e["type"] == "response.output_audio.delta"]
    assert audio_deltas
    assert all(
        len(base64.b64decode(e["delta"])) == STREAMING_TTS_TRACE.chunk_bytes for e in audio_deltas
    )

    done = wire_events[-1]
    assert done["type"] == "response.done"
    usage = done["response"]["usage"]
    assert set(trace.usage_fields) <= set(usage)
    assert_usage_consistent(usage)
