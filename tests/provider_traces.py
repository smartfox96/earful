"""Canonical recorded provider wire traces for behavioral equivalence tests.

Each fixture captures the observable event sequence, timing structure, and payload shape
emitted by a real voice-agent provider so framework-free and adapter tests can verify
that Earful's scripted providers match the real wire contracts without network calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SileroVADTrace:
    """Canonical Silero VAD trace: sub-threshold burst ignored, 50 ms frame-step inference."""

    min_speech_us: int
    min_silence_us: int
    step_us: int
    speeches: tuple[tuple[float, float, str], ...]
    expected_kinds: tuple[str, ...]
    expected_start_us: int
    expected_end_us: int
    expected_speaking_ticks_us: tuple[int, ...]


SILERO_VAD_TRACE = SileroVADTrace(
    min_speech_us=50_000,
    min_silence_us=550_000,
    step_us=50_000,
    speeches=(
        (0.10, 0.12, ""),  # 20 ms burst below 50 ms threshold -> ignored
        (0.50, 0.65, "Hi."),  # 150 ms voiced span -> start at 550 ms, end at 1200 ms
    ),
    expected_kinds=("start", "end"),
    expected_start_us=550_000,
    expected_end_us=1_200_000,
    expected_speaking_ticks_us=tuple(range(600_000, 1_200_000, 50_000)),
)


@dataclass(frozen=True)
class StreamingSTTTrace:
    """Canonical streaming STT trace: progressive cumulative mid-speech interims then final."""

    speech_start: float
    speech_end: float
    stt_delay: float
    transcript: str
    expected_interims: tuple[str, ...]
    expected_final_us: int


STREAMING_STT_TRACE = StreamingSTTTrace(
    speech_start=0.5,
    speech_end=1.5,
    stt_delay=0.1,
    transcript="Book a table for four tonight.",
    expected_interims=(
        "Book",
        "Book a table",
        "Book a table for",
        "Book a table for four tonight.",
    ),
    expected_final_us=1_600_000,
)


@dataclass(frozen=True)
class ChatCompletionsLLMTrace:
    """Canonical streaming Chat Completions trace: text deltas, tool call, and usage."""

    text: str
    tool_name: str
    tool_args: str
    ttft: float
    duration: float
    expected_usage_keys: tuple[str, ...]


CHAT_COMPLETIONS_LLM_TRACE = ChatCompletionsLLMTrace(
    text="One moment while I check availability.",
    tool_name="check_tables",
    tool_args='{"guests": 2}',
    ttft=0.1,
    duration=0.4,
    expected_usage_keys=("input_tokens", "output_tokens"),
)


@dataclass(frozen=True)
class StreamingTTSTrace:
    """Canonical streaming TTS trace: 20 ms PCM chunks paced at synthesis rate + word timings."""

    text: str
    sample_rate: int
    chunk_ms: int
    ttfb: float
    seconds_per_letter: float
    synthesis_rate: float

    @property
    def chunk_samples(self) -> int:
        return self.sample_rate * self.chunk_ms // 1000

    @property
    def chunk_bytes(self) -> int:
        return self.chunk_samples * 2


STREAMING_TTS_TRACE = StreamingTTSTrace(
    text="Table confirmed for tonight.",
    sample_rate=24_000,
    chunk_ms=20,
    ttfb=0.2,
    seconds_per_letter=0.06,
    synthesis_rate=2.0,
)


@dataclass(frozen=True)
class OpenAIGARealtimeTrace:
    """Canonical OpenAI GA Realtime WebSocket protocol event sequence."""

    session_events: tuple[str, ...]
    input_events: tuple[str, ...]
    response_with_tool_events: tuple[str, ...]
    usage_fields: tuple[str, ...]
    barge_in_client_event: str
    tool_followup_client_events: tuple[str, ...]


OPENAI_GA_REALTIME_TRACE = OpenAIGARealtimeTrace(
    session_events=("session.created", "session.updated"),
    input_events=(
        "input_audio_buffer.speech_started",
        "conversation.item.input_audio_transcription.delta",
        "input_audio_buffer.speech_stopped",
        "conversation.item.input_audio_transcription.completed",
    ),
    response_with_tool_events=(
        "response.created",
        "conversation.item.added",
        "response.output_audio.delta",
        "response.output_audio_transcript.delta",
        "response.function_call_arguments.done",
        "response.done",
    ),
    usage_fields=("input_tokens", "output_tokens", "total_tokens"),
    barge_in_client_event="conversation.item.truncate",
    tool_followup_client_events=("conversation.item.create", "response.create"),
)


def is_subsequence(expected: tuple[str, ...], observed: list[str]) -> bool:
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
    "CHAT_COMPLETIONS_LLM_TRACE",
    "OPENAI_GA_REALTIME_TRACE",
    "SILERO_VAD_TRACE",
    "STREAMING_STT_TRACE",
    "STREAMING_TTS_TRACE",
    "assert_usage_consistent",
    "is_subsequence",
]
