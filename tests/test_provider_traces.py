"""Framework-free provider-trace equivalence tests against committed wire fixtures."""

from __future__ import annotations

import base64
import itertools

from provider_traces import (
    OPENAI_CHAT_COMPLETIONS_SSE_TRACE,
    OPENAI_GA_REALTIME_CLIENT_WIRE_TRACE,
    OPENAI_GA_REALTIME_SERVER_WIRE_TRACE,
    SILERO_VAD_CONFIG,
    SILERO_VAD_WIRE_TRACE,
    STREAMING_STT_CONFIG,
    STREAMING_STT_WIRE_TRACE,
    STREAMING_TTS_CONFIG,
    STREAMING_TTS_WIRE_TRACE,
    assert_usage_consistent,
    is_subsequence,
    normalize_chat_completions_trace,
    normalize_stt_trace,
    normalize_tts_trace,
    normalize_vad_trace,
    wire_event_types,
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
    exp_start, exp_end, exp_ticks = normalize_vad_trace(SILERO_VAD_WIRE_TRACE)
    speeches = [UserSpeech(s, e, text) for s, e, text in SILERO_VAD_CONFIG["speeches"]]
    dets = list(
        detections(
            speeches,
            SILERO_VAD_CONFIG["min_speech_us"],
            SILERO_VAD_CONFIG["min_silence_us"],
        )
    )
    assert [d.kind for d in dets] == ["start", "end"]
    assert dets[0].at_us == exp_start
    assert dets[1].at_us == exp_end
    assert dets[0].speech == 1  # sub-threshold speech 0 was ignored

    with_ticks = list(
        detections(
            speeches,
            SILERO_VAD_CONFIG["min_speech_us"],
            SILERO_VAD_CONFIG["min_silence_us"],
            ticks=True,
        )
    )
    speaking_ticks = tuple(d.at_us for d in with_ticks if d.kind == "inference")
    assert speaking_ticks == exp_ticks
    assert all(b - a == SILERO_VAD_CONFIG["step_us"] for a, b in itertools.pairwise(speaking_ticks))


def test_streaming_stt_trace_equivalence():
    exp_interims, exp_final_us, exp_final_text = normalize_stt_trace(STREAMING_STT_WIRE_TRACE)
    speech = UserSpeech(
        STREAMING_STT_CONFIG["speech_start"],
        STREAMING_STT_CONFIG["speech_end"],
        STREAMING_STT_CONFIG["transcript"],
        stt_delay=STREAMING_STT_CONFIG["stt_delay"],
    )
    events = list(transcripts([speech]))
    times = [ev.at_us for ev in events]
    assert times == sorted(times)
    interims = [ev for ev in events if not ev.final]
    finals = [ev for ev in events if ev.final]
    assert tuple(ev.text for ev in interims) == exp_interims
    assert all(speech.start_us < ev.at_us < speech.end_us for ev in interims)
    assert len(finals) == 1
    assert finals[0].text == exp_final_text
    assert finals[0].at_us == exp_final_us


def test_chat_completions_llm_trace_equivalence():
    exp_text, exp_calls, exp_usage = normalize_chat_completions_trace(
        OPENAI_CHAT_COMPLETIONS_SSE_TRACE
    )
    assert_usage_consistent(exp_usage)
    assert len(exp_calls) == 1
    tc = ToolCall(exp_calls[0]["name"], exp_calls[0]["arguments"], call_id=exp_calls[0]["id"])
    reply = Reply(text=exp_text, tool_calls=(tc,), ttft=0.1, duration=0.4)
    items = [{"type": "message", "role": "user", "text": "Can we book for two tonight?"}]
    offered = {
        tc.name: ToolSpec(
            name=tc.name,
            properties=frozenset({"guests"}),
            required=frozenset({"guests"}),
        )
    }
    assert (
        validate_tool_calls(
            [tc], offered=offered, offer_owner="agent", tool_choice="auto", parallel_tool_calls=True
        )
        == []
    )
    prepared = prepare_reply(1, reply, [tc], [], items, ttft={}, durations={})
    assert prepared.text == exp_text
    assert len(prepared.tool_calls) == 1 and prepared.tool_calls[0].name == exp_calls[0]["name"]
    assert prepared.tool_calls[0].arguments == exp_calls[0]["arguments"]
    assert {"input_tokens", "output_tokens"} <= set(prepared.usage)
    assert_usage_consistent(prepared.usage)

    refused = validate_tool_calls([tc], offered=offered, offer_owner="agent", tool_choice="none")
    assert any("tool_choice='none'" in err for err in refused)


def test_streaming_tts_trace_equivalence():
    exp_times, exp_sizes, exp_words = normalize_tts_trace(STREAMING_TTS_WIRE_TRACE)
    assert exp_words == STREAMING_TTS_CONFIG["text"].split()
    chunk_samples = STREAMING_TTS_CONFIG["sample_rate"] * STREAMING_TTS_CONFIG["chunk_ms"] // 1000
    pcm = b"\x01\x00" * (chunk_samples * len(exp_times))

    async def _run():
        pacer = VoicePacer(
            t0_us=0,
            ttfb_us=to_us(STREAMING_TTS_CONFIG["ttfb"]),
            sample_rate=STREAMING_TTS_CONFIG["sample_rate"],
            rate=STREAMING_TTS_CONFIG["synthesis_rate"],
        )
        out = []
        async for piece in pacer.chunks(pcm, lambda _of, _us: None):
            out.append((now_us(), len(piece)))
        return out

    chunks = run_virtual(_run)
    assert [t for t, _ in chunks] == exp_times
    assert [size for _, size in chunks] == exp_sizes


def test_openai_ga_realtime_wire_trace_equivalence():
    server_types = wire_event_types(OPENAI_GA_REALTIME_SERVER_WIRE_TRACE)
    client_types = wire_event_types(OPENAI_GA_REALTIME_CLIENT_WIRE_TRACE)
    assert set(client_types) == {
        "session.update",
        "conversation.item.create",
        "response.create",
        "conversation.item.truncate",
    }
    resp_start = server_types.index("response.created")
    expected_input = [
        t
        for t in server_types[:resp_start]
        if t.startswith(("input_audio_buffer.", "conversation.item."))
    ]
    expected_response = server_types[resp_start:]
    expected_audio_bytes = len(
        base64.b64decode(
            next(
                e["delta"]
                for e in OPENAI_GA_REALTIME_SERVER_WIRE_TRACE
                if e["type"] == "response.output_audio.delta"
            )
        )
    )
    expected_usage_keys = set(OPENAI_GA_REALTIME_SERVER_WIRE_TRACE[-1]["response"]["usage"])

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
            tts_synthesis_rate=STREAMING_TTS_CONFIG["synthesis_rate"],
        )
        timeline_kinds: list[str] = []
        for ev in server.timeline():
            if ev.kind == "vad_start":
                timeline_kinds.append("input_audio_buffer.speech_started")
            elif ev.kind == "interim":
                timeline_kinds.append("conversation.item.input_audio_transcription.delta")
            elif ev.kind == "vad_end":
                timeline_kinds.extend(
                    (
                        "input_audio_buffer.speech_stopped",
                        "input_audio_buffer.committed",
                        "conversation.item.added",
                    )
                )
            elif ev.kind == "final":
                timeline_kinds.append("conversation.item.input_audio_transcription.completed")

        from earful.scripted.parties.realtime_wire import stream_openai_events

        server.record_user_speech(0, speeches[0].transcript)
        rt5_server = ScriptedRealtimeServer(
            Ledger(now_us, run="trace-rt5"),
            lambda _items: Reply(text="Ok."),
            [],
            [UserSpeech(0.5, 1.0, "One.", stt_delay=1.1), UserSpeech(1.8, 2.3, "Two.")],
            WorldOrigin(Ledger(now_us, run="trace-rt5-o")),
        )
        rt5_server.on_vad_start(0)
        assert not rt5_server.on_vad_end(0)
        rt5_server.on_vad_start(1)
        assert not rt5_server.on_final(0, "One.")  # RT5: open segment 2 blocks slow final 0
        resp = server.prepare_response()
        assert len(server.history_items()) == 1  # state-on-emit: not committed before streaming!
        wire_events = []
        async for msg in stream_openai_events(server, resp):
            wire_events.append(msg)
        assert (
            len(server.history_items()) == 3
        )  # user + assistant + function_call committed on emit
        return timeline_kinds, wire_events

    timeline_kinds, wire_events = run_virtual(_run)
    observed_types = wire_event_types(wire_events)
    assert is_subsequence(expected_input, timeline_kinds)
    assert is_subsequence(expected_response, observed_types)
    assert observed_types.index("response.output_audio_transcript.delta") < observed_types.index(
        "response.output_audio.delta"
    )

    audio_deltas = [e for e in wire_events if e["type"] == "response.output_audio.delta"]
    assert audio_deltas
    assert all(len(base64.b64decode(e["delta"])) == expected_audio_bytes for e in audio_deltas)

    done = wire_events[-1]
    assert done["type"] == "response.done"
    usage = done["response"]["usage"]
    assert expected_usage_keys <= set(usage)
    assert_usage_consistent(usage)
