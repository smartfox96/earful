"""What the Pipecat adapter does with each setting an application makes (see
``earful.scripted.settings``). An entrypoint's settings; a ``bot=`` case sets its own."""

from __future__ import annotations

from ..scripted.settings import CARRIED, OVERRIDDEN, REFUSED, Setting

SETTINGS = (
    Setting("an STT, LLM or TTS service a Pipeline lists", OVERRIDDEN, "substituted"),
    Setting(
        "a service inside a ServiceSwitcher, LLMSwitcher or ParallelPipeline",
        REFUSED,
        "CaseRefused naming the holder",
    ),
    Setting("a second LLMService or TTSService in the pipeline", REFUSED, "CaseRefused"),
    Setting("OpenAIRealtimeLLMService, its connection", OVERRIDDEN, "substituted.realtime_llm"),
    Setting("another speech-to-speech service", REFUSED, "CaseRefused"),
    Setting(
        "LLMService function_call_timeout_secs, run_in_parallel, group_parallel_tools, "
        "enable_async_tool_cancellation",
        CARRIED,
        "carried.llm.<name>",
    ),
    Setting(
        "the VAD analyzer of the user aggregator or of a VADProcessor",
        OVERRIDDEN,
        "substituted.vad",
    ),
    Setting("that analyzer's start_secs and stop_secs", CARRIED, "providers.vad, session timing"),
    Setting("a turn analyzer such as SmartTurn", OVERRIDDEN, "substituted.turn_analyzer"),
    Setting("LLM turn completion", OVERRIDDEN, "substituted.turn_completion"),
    Setting("enable_auto_context_summarization", REFUSED, "CaseRefused"),
    Setting("PipelineWorker idle_timeout_secs", CARRIED, "the worker keeps it"),
    Setting(
        "a voice that gives word times (push_text_frames=False)",
        CARRIED,
        "carried.tts.word_timestamps, providers.tts.word_timestamps",
    ),
    Setting(
        "Case(tts_word_timestamps=True) over a voice that gives none",
        OVERRIDDEN,
        "substituted.tts.word_timestamps",
    ),
    Setting(
        "Case(tts_word_timestamps=False) over a voice that gives them",
        OVERRIDDEN,
        "substituted.tts.word_timestamps",
    ),
)

__all__ = ["SETTINGS"]
