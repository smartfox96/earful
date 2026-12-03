"""Semantic checks on the timeline and occurrences declared by a case."""

from __future__ import annotations

from collections.abc import Hashable
from typing import TypeVar

Key = TypeVar("Key", bound=Hashable)


def repeated(key: Key, seen: set[Key]) -> bool:
    if key in seen:
        return True
    seen.add(key)
    return False


def empty_speech(start: int, end: int) -> bool:
    return end <= start


def overlaps(previous_end: float, start: float) -> bool:
    return start < previous_end


def after_hangup(end: int, hangup: int) -> bool:
    return end > hangup


def fault_scope(kind: str) -> str:
    """Which occurrence counter ``kind`` shares: at most one fault per (scope, nth)."""
    if kind.startswith("backend."):
        return "backend"
    if kind.startswith("llm."):
        return "llm"
    if kind in ("tts.burst", "tts.stall"):
        return "tts.pacing"
    if kind.startswith("turn."):
        return "turn"
    return kind


def wrong_wait(kind: str, wait: float | None) -> bool:
    if kind in ("backend.error", "llm.tool_only", "tts.burst"):
        return wait is not None
    if kind in (
        "http.connection_reset",
        "tts.drop_word_events",
        "llm.cancelled_stream",
        "user.mid_speech_hangup",
        "client.duplicate_write",
        "session.close_with_write_pending",
    ):
        return False
    return wait is None
