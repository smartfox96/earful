"""Committed real-protocol provider wire traces and normalizers for equivalence tests.

Each fixture holds concrete JSON/event payload sequences matching the wire contracts of
Silero VAD, streaming STT, OpenAI Chat Completions SSE, streaming TTS, and OpenAI GA
Realtime WebSockets, along with normalizers used to compare Earful's scripted parties
and adapters against those wire shapes without live network calls.
"""

from __future__ import annotations

import base64
from typing import Any

# ---------------------------------------------------------------------------
# 1. Silero VAD frame-step wire trace (50 ms inference steps, 50 ms min_speech,
#    550 ms min_silence). A 20 ms burst at [0.10, 0.12] stays below min_speech;
#    a 150 ms utterance at [0.50, 0.65] opens at 550 ms and closes at 1200 ms.
# ---------------------------------------------------------------------------
SILERO_VAD_CONFIG: dict[str, Any] = {
    "min_speech_us": 50_000,
    "min_silence_us": 550_000,
    "step_us": 50_000,
    "speeches": (
        (0.10, 0.12, ""),
        (0.50, 0.65, "Hi."),
    ),
}

SILERO_VAD_WIRE_TRACE: tuple[dict[str, Any], ...] = (
    {
        "type": "START_OF_SPEECH",
        "timestamp_us": 550_000,
        "speech_duration_us": 50_000,
        "silence_duration_us": 0,
        "speaking": True,
    },
    *(
        {
            "type": "INFERENCE_DONE",
            "timestamp_us": ts,
            "speech_duration_us": ts - 500_000,
            "silence_duration_us": max(0, ts - 650_000),
            "speaking": True,
        }
        for ts in range(600_000, 1_200_000, 50_000)
    ),
    {
        "type": "END_OF_SPEECH",
        "timestamp_us": 1_200_000,
        "speech_duration_us": 150_000,
        "silence_duration_us": 550_000,
        "speaking": False,
    },
)


def normalize_vad_trace(
    events: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> tuple[int, int, tuple[int, ...]]:
    """Extract (start_us, end_us, speaking_inference_ticks_us) from VAD wire events."""
    starts = [e["timestamp_us"] for e in events if e["type"] == "START_OF_SPEECH"]
    ends = [e["timestamp_us"] for e in events if e["type"] == "END_OF_SPEECH"]
    ticks = tuple(
        e["timestamp_us"]
        for e in events
        if e["type"] == "INFERENCE_DONE" and e.get("speaking") is True
    )
    assert len(starts) == 1 and len(ends) == 1
    return starts[0], ends[0], ticks


# ---------------------------------------------------------------------------
# 2. Streaming STT wire trace (Deepgram-style Results payloads with cumulative
#    progressive mid-speech interims followed by a final transcript).
# ---------------------------------------------------------------------------
STREAMING_STT_CONFIG: dict[str, Any] = {
    "speech_start": 0.5,
    "speech_end": 1.5,
    "stt_delay": 0.1,
    "transcript": "Book a table for four tonight.",
}

STREAMING_STT_WIRE_TRACE: tuple[dict[str, Any], ...] = (
    {
        "type": "Results",
        "is_final": False,
        "at_us": 700_000,
        "channel": {"alternatives": [{"transcript": "Book"}]},
    },
    {
        "type": "Results",
        "is_final": False,
        "at_us": 900_000,
        "channel": {"alternatives": [{"transcript": "Book a table"}]},
    },
    {
        "type": "Results",
        "is_final": False,
        "at_us": 1_100_000,
        "channel": {"alternatives": [{"transcript": "Book a table for"}]},
    },
    {
        "type": "Results",
        "is_final": False,
        "at_us": 1_300_000,
        "channel": {"alternatives": [{"transcript": "Book a table for four tonight."}]},
    },
    {
        "type": "Results",
        "is_final": True,
        "at_us": 1_600_000,
        "channel": {"alternatives": [{"transcript": "Book a table for four tonight."}]},
    },
)


def normalize_stt_trace(
    events: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> tuple[tuple[str, ...], int, str]:
    """Extract (interim_texts, final_us, final_text) from streaming STT wire payloads."""
    interims = tuple(
        e["channel"]["alternatives"][0]["transcript"] for e in events if not e["is_final"]
    )
    finals = [e for e in events if e["is_final"]]
    assert len(finals) == 1
    return interims, finals[0]["at_us"], finals[0]["channel"]["alternatives"][0]["transcript"]


# ---------------------------------------------------------------------------
# 3. OpenAI Chat Completions SSE wire trace (streamed text deltas, streamed
#    tool_calls delta, finish_reason="tool_calls", and final usage chunk).
# ---------------------------------------------------------------------------
OPENAI_CHAT_COMPLETIONS_SSE_TRACE: tuple[dict[str, Any], ...] = (
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [
            {"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}
        ],
    },
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [
            {"index": 0, "delta": {"content": "One moment while I "}, "finish_reason": None}
        ],
    },
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [
            {"index": 0, "delta": {"content": "check availability."}, "finish_reason": None}
        ],
    },
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call-1-1",
                            "type": "function",
                            "function": {"name": "check_tables", "arguments": '{"guests": '},
                        }
                    ]
                },
                "finish_reason": None,
            }
        ],
    },
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [
            {
                "index": 0,
                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "2}"}}]},
                "finish_reason": None,
            }
        ],
    },
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
    },
    {
        "id": "chatcmpl-trace-1",
        "object": "chat.completion.chunk",
        "choices": [],
        "usage": {"prompt_tokens": 12, "completion_tokens": 14, "total_tokens": 26},
    },
)


def normalize_chat_completions_trace(
    chunks: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> tuple[str, list[dict[str, str]], dict[str, int]]:
    """Reassemble (text, tool_calls, usage) from OpenAI Chat Completions SSE chunks."""
    text_parts: list[str] = []
    calls_by_idx: dict[int, dict[str, str]] = {}
    usage: dict[str, int] = {}
    for chunk in chunks:
        if chunk.get("usage"):
            usage = dict(chunk["usage"])
        for choice in chunk.get("choices", ()):
            delta = choice.get("delta") or {}
            if delta.get("content"):
                text_parts.append(delta["content"])
            for tc in delta.get("tool_calls", ()):
                idx = tc["index"]
                slot = calls_by_idx.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
    ordered_calls = [calls_by_idx[i] for i in sorted(calls_by_idx)]
    return "".join(text_parts), ordered_calls, usage


# ---------------------------------------------------------------------------
# 4. Streaming TTS wire trace (24 kHz mono 16-bit 20 ms PCM chunks = 960 bytes,
#    2-chunk 40 ms prebuffer at 200 ms TTFB, then 10 ms pacing at 2.0x rate,
#    with word-timestamp alignment frames).
# ---------------------------------------------------------------------------
STREAMING_TTS_CONFIG: dict[str, Any] = {
    "text": "Table confirmed for tonight.",
    "sample_rate": 24_000,
    "chunk_ms": 20,
    "ttfb": 0.2,
    "seconds_per_letter": 0.06,
    "synthesis_rate": 2.0,
}

STREAMING_TTS_WIRE_TRACE: tuple[dict[str, Any], ...] = (
    {"type": "word", "word": "Table", "start_s": 0.0},
    {"type": "word", "word": "confirmed", "start_s": 0.30},
    {"type": "word", "word": "for", "start_s": 0.84},
    {"type": "word", "word": "tonight.", "start_s": 1.02},
    {"type": "audio", "at_us": 200_000, "sample_rate": 24_000, "pcm_bytes": 960},
    {"type": "audio", "at_us": 200_000, "sample_rate": 24_000, "pcm_bytes": 960},
    {"type": "audio", "at_us": 210_000, "sample_rate": 24_000, "pcm_bytes": 960},
    {"type": "audio", "at_us": 220_000, "sample_rate": 24_000, "pcm_bytes": 960},
    {"type": "audio", "at_us": 230_000, "sample_rate": 24_000, "pcm_bytes": 960},
)


def normalize_tts_trace(
    events: tuple[dict[str, Any], ...] | list[dict[str, Any]],
) -> tuple[list[int], list[int], list[str]]:
    """Extract (chunk_times_us, chunk_byte_sizes, words) from streaming TTS wire payloads."""
    audio = [e for e in events if e["type"] == "audio"]
    words = [e["word"] for e in events if e["type"] == "word"]
    return [e["at_us"] for e in audio], [e["pcm_bytes"] for e in audio], words


# ---------------------------------------------------------------------------
# 5. OpenAI GA Realtime WebSocket server & client wire traces.
# ---------------------------------------------------------------------------
_PCM_20MS_B64 = base64.b64encode(b"\x00\x00" * 480).decode("ascii")

OPENAI_GA_REALTIME_SERVER_WIRE_TRACE: tuple[dict[str, Any], ...] = (
    {
        "event_id": "evt_1",
        "type": "session.created",
        "session": {
            "type": "realtime",
            "model": "gpt-realtime-2.1",
            "output_modalities": ["audio"],
        },
    },
    {
        "event_id": "evt_2",
        "type": "session.updated",
        "session": {
            "type": "realtime",
            "model": "gpt-realtime-2.1",
            "output_modalities": ["audio"],
        },
    },
    {
        "event_id": "evt_3",
        "type": "input_audio_buffer.speech_started",
        "audio_start_ms": 500,
        "item_id": "rt_user_0",
    },
    {
        "event_id": "evt_4",
        "type": "conversation.item.input_audio_transcription.delta",
        "item_id": "rt_user_0",
        "delta": "Book a table",
    },
    {
        "event_id": "evt_5",
        "type": "input_audio_buffer.speech_stopped",
        "audio_end_ms": 1200,
        "item_id": "rt_user_0",
    },
    {
        "event_id": "evt_6",
        "type": "input_audio_buffer.committed",
        "previous_item_id": None,
        "item_id": "rt_user_0",
    },
    {
        "event_id": "evt_7",
        "type": "conversation.item.added",
        "item": {"id": "rt_user_0", "type": "message", "role": "user", "status": "completed"},
    },
    {
        "event_id": "evt_8",
        "type": "conversation.item.input_audio_transcription.completed",
        "item_id": "rt_user_0",
        "transcript": "Book a table for two.",
    },
    {
        "event_id": "evt_9",
        "type": "response.created",
        "response": {"id": "resp_1", "status": "in_progress"},
    },
    {
        "event_id": "evt_10",
        "type": "response.output_item.added",
        "response_id": "resp_1",
        "output_index": 0,
        "item": {"id": "item_1", "type": "message", "role": "assistant", "status": "in_progress"},
    },
    {
        "event_id": "evt_11",
        "type": "conversation.item.added",
        "item": {"id": "item_1", "type": "message", "role": "assistant", "status": "in_progress"},
    },
    {
        "event_id": "evt_12",
        "type": "response.output_audio_transcript.delta",
        "response_id": "resp_1",
        "item_id": "item_1",
        "delta": "One",
    },
    {
        "event_id": "evt_13",
        "type": "response.output_audio.delta",
        "response_id": "resp_1",
        "item_id": "item_1",
        "delta": _PCM_20MS_B64,
    },
    {
        "event_id": "evt_14",
        "type": "response.output_item.done",
        "response_id": "resp_1",
        "output_index": 0,
        "item": {"id": "item_1", "type": "message", "role": "assistant", "status": "completed"},
    },
    {
        "event_id": "evt_15",
        "type": "response.output_item.added",
        "response_id": "resp_1",
        "output_index": 1,
        "item": {
            "id": "fc_1",
            "type": "function_call",
            "call_id": "call-1-1",
            "name": "create_booking",
            "status": "in_progress",
        },
    },
    {
        "event_id": "evt_16",
        "type": "conversation.item.added",
        "item": {
            "id": "fc_1",
            "type": "function_call",
            "call_id": "call-1-1",
            "name": "create_booking",
            "status": "in_progress",
        },
    },
    {
        "event_id": "evt_17",
        "type": "response.function_call_arguments.done",
        "response_id": "resp_1",
        "item_id": "fc_1",
        "output_index": 1,
        "call_id": "call-1-1",
        "name": "create_booking",
        "arguments": '{"guests": 2}',
    },
    {
        "event_id": "evt_18",
        "type": "response.output_item.done",
        "response_id": "resp_1",
        "output_index": 1,
        "item": {
            "id": "fc_1",
            "type": "function_call",
            "call_id": "call-1-1",
            "name": "create_booking",
            "status": "completed",
        },
    },
    {
        "event_id": "evt_19",
        "type": "response.done",
        "response": {
            "id": "resp_1",
            "status": "completed",
            "usage": {"input_tokens": 10, "output_tokens": 8, "total_tokens": 18},
        },
    },
)

OPENAI_GA_REALTIME_CLIENT_WIRE_TRACE: tuple[dict[str, Any], ...] = (
    {
        "type": "session.update",
        "session": {"type": "realtime", "output_modalities": ["audio"]},
    },
    {
        "type": "conversation.item.create",
        "item": {
            "type": "function_call_output",
            "call_id": "call-1-1",
            "output": "Booked ok.",
        },
    },
    {"type": "response.create"},
    {
        "type": "conversation.item.truncate",
        "item_id": "item_2",
        "content_index": 0,
        "audio_end_ms": 420,
    },
)


def wire_event_types(messages: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> list[str]:
    """Return the ordered list of protocol ``type`` values from wire payloads."""
    return [str(m["type"]) for m in messages]


def is_subsequence(expected: tuple[str, ...] | list[str], observed: list[str]) -> bool:
    """Whether every event type in ``expected`` appears in ``observed`` in order."""
    it = iter(observed)
    return all(target in it for target in expected)


def assert_usage_consistent(usage: dict[str, Any]) -> None:
    """Verify token usage fields are positive integers with consistent totals when present."""
    inp = usage.get("input_tokens", usage.get("prompt_tokens"))
    out = usage.get("output_tokens", usage.get("completion_tokens"))
    assert isinstance(inp, int) and not isinstance(inp, bool) and inp > 0
    assert isinstance(out, int) and not isinstance(out, bool) and out > 0
    if "total_tokens" in usage:
        assert usage["total_tokens"] == inp + out


__all__ = [
    "OPENAI_CHAT_COMPLETIONS_SSE_TRACE",
    "OPENAI_GA_REALTIME_CLIENT_WIRE_TRACE",
    "OPENAI_GA_REALTIME_SERVER_WIRE_TRACE",
    "SILERO_VAD_CONFIG",
    "SILERO_VAD_WIRE_TRACE",
    "STREAMING_STT_CONFIG",
    "STREAMING_STT_WIRE_TRACE",
    "STREAMING_TTS_CONFIG",
    "STREAMING_TTS_WIRE_TRACE",
    "assert_usage_consistent",
    "is_subsequence",
    "normalize_chat_completions_trace",
    "normalize_stt_trace",
    "normalize_tts_trace",
    "normalize_vad_trace",
    "wire_event_types",
]
