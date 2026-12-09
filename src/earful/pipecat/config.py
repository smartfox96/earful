"""The scenario header for a Pipecat pipeline."""

from __future__ import annotations

from typing import Any

from ..core.timebase import to_us
from ..scripted.case import check_intent_tools
from ..scripted.header import declarations
from .case import Case


def _header(
    case: Case,
    tools: set[str],
    options: dict[str, Any],
    *,
    substituted: dict[str, str] | None = None,
    carried: dict[str, Any] | None = None,
    session_override: dict[str, Any] | None = None,
    vad_override: tuple[float, float] | None = None,
    allow_dynamic_tools: bool = False,
) -> dict[str, Any]:
    if not allow_dynamic_tools and "*" not in tools:
        check_intent_tools(case, tools | case.effects.keys())
    vad_start, vad_stop = (
        vad_override
        if vad_override is not None
        else (
            case.vad_start_secs,
            case.vad_stop_secs,
        )
    )
    session: dict[str, Any] = {
        # Pipecat interrupts when the turn starts, which the VAD strategy does as
        # soon as the VAD reports speech: after start_secs of it, and no later.
        "min_interruption_duration_us": to_us(vad_start),
        "false_interruption_timeout_us": None,  # Pipecat does not resume a reply
        # The turn ends user_speech_timeout after the VAD reports the end of speech.
        "min_endpointing_delay_us": to_us(case.user_speech_timeout),
        "max_endpointing_delay_us": to_us(case.user_turn_stop_timeout),
        "turn_end_delay_us": to_us(vad_stop) + to_us(case.user_speech_timeout),
        "turn_detection": None,
        "extra_options": options,
    }
    if session_override:
        session.update(session_override)
    header: dict[str, Any] = {
        **declarations(case, tools, case.effects),
        "session": session,
        "providers": {
            "vad": {
                "min_speech_us": to_us(vad_start),
                "min_silence_us": to_us(vad_stop),
            },
            "tts": {
                "seconds_per_letter_us": to_us(case.seconds_per_letter),
                "ttfb_us": to_us(case.tts_ttfb),
                "word_timestamps": bool(
                    (carried or {}).get("tts.word_timestamps", case.tts_word_timestamps)
                ),
                **(
                    {"chunk_interval_us": round(20_000 / case.tts_synthesis_rate)}
                    if case.tts_synthesis_rate != 2.0
                    else {}
                ),
            },
            "sink": {"can_pause": False},
            "backend": {"mode": case.backend_mode},
        },
    }
    if substituted:
        header["substituted"] = dict(substituted)
    if carried:
        header["carried"] = dict(carried)
    return header
