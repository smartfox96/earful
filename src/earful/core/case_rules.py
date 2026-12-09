"""Semantic checks on the timeline and occurrences declared by a case, and what each fault is
on an HTTP route."""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass
from typing import Literal, TypeVar

Key = TypeVar("Key", bound=Hashable)

# What the byte server counts a fault's nth by: backend writes (shared with effect()), the
# requests it accepts a connection for, or the connection attempts the seam sees.
Counter = Literal["write", "request", "connection"]


@dataclass(frozen=True)
class HttpRow:
    """One fault as a server does it on an HTTP route: ``refused`` rows are refused by name."""

    of: str
    when: str  # which declarations of the kind the row is about, such as "with a time"
    server: str
    counter: Counter
    refused: bool = False


_TIMEOUT_REFUSED = (
    "backend.timeout is refused on an HTTP route: a timeout is the client's. Declare "
    "`backend.stall` when the application has its own timeout and you want it to fire; "
    "`http.connection_reset` with a time for 'the write is applied and the caller is told "
    "of a failure'"
)
_DUPLICATE_REFUSED = (
    "client.duplicate_write is refused on an HTTP route: it is a client's act, and the client "
    "library's own retry is the real one"
)

HTTP_FAULTS: tuple[HttpRow, ...] = (
    HttpRow(
        "backend.latency",
        "",
        "the write is applied at its scheduled time; the answer comes after the latency",
        "write",
    ),
    HttpRow(
        "backend.error",
        "",
        "the write is not applied; the server answers with the route's error status",
        "write",
    ),
    HttpRow(
        "backend.stall",
        "",
        "the server reads the request and never answers; the write is not applied, or applied "
        "at read when the fault says `applied=True`",
        "write",
    ),
    HttpRow(
        "backend.drop",
        "with a time",
        "the server reads the request, does not apply the write, and closes the connection "
        "without an answer after that time",
        "write",
    ),
    HttpRow(
        "http.connection_reset",
        "without a time",
        "the server closes the connection before it reads the request. The request still "
        "counts as received for A2 when its route names an intent: nothing was applied",
        "request",
    ),
    HttpRow(
        "http.connection_reset",
        "with a time",
        "the server reads the request, applies the write at read, and closes the connection "
        "without an answer after that time",
        "request",
    ),
    HttpRow(
        "backend.applied_then_error",
        "",
        "the write is applied and the server answers with the route's error status",
        "write",
    ),
    HttpRow(
        "http.connection_refused",
        "",
        "the connection attempt fails at the seam with the client's own connect error",
        "connection",
    ),
    HttpRow(
        "http.connection_aborted",
        "with a time",
        "the server reads the request, applies the write at read, and the connection ends "
        "with a reset instead of an end of file",
        "request",
    ),
    HttpRow("backend.timeout", "", _TIMEOUT_REFUSED, "write", refused=True),
    HttpRow("client.duplicate_write", "", _DUPLICATE_REFUSED, "write", refused=True),
    HttpRow(
        "session.close_with_write_pending",
        "",
        "unchanged: the session is asked to close while the write is under way",
        "write",
    ),
)
# Faults of the voice, the model, the turn and the user: none of them reaches a request.
NOT_ON_HTTP = (
    "stt.trailing_interim",
    "stt.revise",
    "llm.stall",
    "llm.cancelled_stream",
    "llm.tool_only",
    "tts.drop_word_events",
    "tts.burst",
    "tts.stall",
    "tts.reconnect_delay",
    "turn.early_eou",
    "turn.late_eou",
    "user.mid_speech_hangup",
)
# Kinds the byte server alone can do: on an effect() write they are refused.
HTTP_ONLY = ("backend.stall", "backend.applied_then_error")


def http_refusal(of: str) -> str | None:
    """The text a fault of kind ``of`` is refused with on an HTTP write, or None."""
    return next((row.server for row in HTTP_FAULTS if row.of == of and row.refused), None)


def http_write_faults() -> tuple[str, ...]:
    """The fault kinds a search adds to an HTTP write, counted by its backend write number."""
    return tuple(
        dict.fromkeys(
            row.of
            for row in HTTP_FAULTS
            if row.counter == "write" and not row.refused and row.of != "backend.latency"
        )
    )


def http_table_markdown() -> str:
    """The table of ``HTTP_FAULTS`` as the docs show it."""
    lines = ["| Fault | On an HTTP route |", "| --- | --- |"]
    for row in HTTP_FAULTS:
        name = f"`{row.of}` {row.when}".strip()
        lines.append(f"| {name} | {row.server} |")
    return "\n".join(lines)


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
    if kind in ("http.connection_reset", "http.connection_aborted"):
        return "http request"
    return kind


def wrong_wait(kind: str, wait: float | None) -> bool:
    if kind in (
        "backend.error",
        "backend.stall",
        "backend.applied_then_error",
        "http.connection_refused",
        "llm.tool_only",
        "tts.burst",
    ):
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
