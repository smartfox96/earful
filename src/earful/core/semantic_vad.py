"""Turnprobe-calibrated OpenAI Realtime semantic VAD wait times and configuration parsing.

Empirical basis: 575 live ``turnprobe`` trials against ``gpt-realtime-2.1`` and
``gpt-4o-realtime-preview`` across complete clauses, trailing conjunctions/hesitations,
dictation digits, and eagerness settings (``low``, ``medium``, ``auto``, ``high``)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

COMPLETE_CLAUSE_US = 680_000

INCOMPLETE_EAGERNESS_US: dict[str, int] = {
    "high": 1_050_000,
    "auto": 1_450_000,
    "medium": 1_450_000,
    "low": 2_450_000,
}

SEMANTIC_EOU_BOUNDS_US: dict[str, tuple[int, int]] = {
    "high": (500_000, 2_000_000),
    "auto": (500_000, 4_000_000),
    "medium": (500_000, 4_000_000),
    "low": (500_000, 8_000_000),
}

_CLOSERS = "\"'”’)]}」』）】》»"
_TERMINATORS = (".", "?", "!", "。", "？", "！")
_SPACED_ELLIPSIS = re.compile(r"\.\s+\.$")


def is_complete_clause(transcript: str) -> bool:
    """Whether ``transcript`` ends with terminal sentence punctuation (excluding ellipses)."""
    trimmed = transcript.strip().rstrip(_CLOSERS).rstrip()
    if not trimmed:
        return False
    if trimmed.endswith(("..", "…", ",", ";", ":", "-", "—")):
        return False
    if _SPACED_ELLIPSIS.search(trimmed):
        return False
    return trimmed.endswith(_TERMINATORS)


def semantic_vad_wait_us(transcript: str, eagerness: str = "auto") -> int:
    """Calibrated post-speech silence wait (in microseconds) before semantic VAD commits EOU."""
    level = (eagerness or "auto").strip().lower()
    if not transcript.strip() or is_complete_clause(transcript):
        return COMPLETE_CLAUSE_US
    return INCOMPLETE_EAGERNESS_US.get(level, INCOMPLETE_EAGERNESS_US["auto"])


@dataclass(frozen=True)
class TurnDetectionSpec:
    """Normalized turn-detection configuration for ``ScriptedRealtimeServer``."""

    mode: str  # "server_vad", "semantic_vad", or "disabled"
    silence_us: int | None = None
    eagerness: str = "auto"

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.mode}
        if self.mode == "semantic_vad":
            out["eagerness"] = self.eagerness
        elif self.mode == "server_vad" and self.silence_us is not None:
            out["silence_duration_ms"] = self.silence_us // 1000
        return out


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _has_turn_detection(obj: Any) -> bool:
    """Whether ``obj`` explicitly declares or sets ``turn_detection`` (including ``None``)."""
    if isinstance(obj, dict):
        return "turn_detection" in obj
    fields_set = getattr(obj, "model_fields_set", None)
    if isinstance(fields_set, (set, frozenset)):
        return "turn_detection" in fields_set or getattr(obj, "turn_detection", None) is not None
    v1_fields_set = getattr(obj, "__fields_set__", None)
    if isinstance(v1_fields_set, (set, frozenset)):
        return "turn_detection" in v1_fields_set or getattr(obj, "turn_detection", None) is not None
    if hasattr(obj, "turn_detection"):
        val = obj.turn_detection
        return type(val).__name__ not in ("NotGiven", "_NotGiven", "Omit")
    return False


def _unwrap_td_container(raw: Any) -> tuple[bool, Any]:
    """Extract ``turn_detection`` from a session/properties container if ``raw`` is one."""
    if raw is None:
        return False, None
    kind = _field(raw, "type")
    if isinstance(kind, str) and kind in ("semantic_vad", "server_vad", "none"):
        return True, raw
    audio = _field(raw, "audio")
    inp = _field(audio, "input") if audio is not None else None
    if inp is not None and _has_turn_detection(inp):
        return True, _field(inp, "turn_detection")
    if _has_turn_detection(raw):
        return True, _field(raw, "turn_detection")
    return False, raw


def parse_turn_detection(raw: Any) -> TurnDetectionSpec | None:
    """Parse an OpenAI/LiveKit/Pipecat ``turn_detection`` value or session container."""
    found_in_container, target = _unwrap_td_container(raw)
    if target is None:
        return TurnDetectionSpec("disabled") if found_in_container else None
    if target is False:
        return TurnDetectionSpec("disabled")
    kind_raw = _field(target, "type")
    if kind_raw is not None and hasattr(kind_raw, "value"):
        kind_raw = kind_raw.value
    if not isinstance(kind_raw, str):
        return None
    kind = kind_raw.strip().lower()
    if kind in ("none", "disabled"):
        return TurnDetectionSpec("disabled")
    if kind == "semantic_vad":
        eag_raw = _field(target, "eagerness")
        if eag_raw is not None and hasattr(eag_raw, "value"):
            eag_raw = eag_raw.value
        eag = str(eag_raw).strip().lower() if isinstance(eag_raw, str) and eag_raw else "auto"
        if eag not in INCOMPLETE_EAGERNESS_US:
            eag = "auto"
        return TurnDetectionSpec("semantic_vad", eagerness=eag)
    if kind == "server_vad":
        ms = _field(target, "silence_duration_ms")
        silence_us: int | None = None
        if isinstance(ms, (int, float)) and not isinstance(ms, bool):
            ms_f = float(ms)
            if not math.isfinite(ms_f) or ms_f < 0:
                raise ValueError(
                    f"server_vad silence_duration_ms must be finite and >= 0, got {ms!r}"
                )
            silence_us = int(ms_f * 1000)
        return TurnDetectionSpec("server_vad", silence_us=silence_us)
    return None


__all__ = [
    "COMPLETE_CLAUSE_US",
    "INCOMPLETE_EAGERNESS_US",
    "SEMANTIC_EOU_BOUNDS_US",
    "TurnDetectionSpec",
    "is_complete_clause",
    "parse_turn_detection",
    "semantic_vad_wait_us",
]
