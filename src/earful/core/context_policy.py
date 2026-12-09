"""Declared context transformation policy (``ContextPolicy``) and explicit context annotations."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

T = TypeVar("T")

_WINDOWS = ("all", "sliding")
_HANDOFFS = ("inherit", "fresh_allowed")

# Run-local registry: id(item) -> (reason, item_ref) so Python cannot reuse an id during a run.
_MARKS: ContextVar[dict[int, tuple[str, Any]] | None] = ContextVar(
    "earful_context_marks", default=None
)
_ACTIVE_OP: ContextVar[str | None] = ContextVar("earful_context_op", default=None)


@dataclass(frozen=True)
class ContextPolicy:
    """Declared intentional transformations an application makes to its model context."""

    window: Literal["all", "sliding"] = "all"
    min_kept_turns: int = 1
    allow_system_injections: bool = True
    allow_synthetic_turns: bool = False
    allow_synthetic_tools: bool = False
    redact_patterns: tuple[tuple[str, str], ...] = ()
    compact_tool_outputs: bool = False
    handoff: Literal["inherit", "fresh_allowed"] = "inherit"

    def __post_init__(self) -> None:
        if self.window not in _WINDOWS:
            raise ValueError(f"window must be one of {list(_WINDOWS)}, not {self.window!r}")
        if type(self.min_kept_turns) is not int or self.min_kept_turns < 0:
            raise ValueError(
                f"min_kept_turns must be a nonnegative integer, not {self.min_kept_turns!r}"
            )
        if self.handoff not in _HANDOFFS:
            raise ValueError(f"handoff must be one of {list(_HANDOFFS)}, not {self.handoff!r}")
        for entry in self.redact_patterns:
            if (
                not isinstance(entry, (tuple, list))
                or len(entry) != 2
                or not isinstance(entry[0], str)
                or not isinstance(entry[1], str)
            ):
                raise ValueError(
                    "redact_patterns must be pairs of (regex_pattern, replacement) strings"
                )
            try:
                re.compile(entry[0]).sub(entry[1], "")
            except re.error as exc:
                raise ValueError(f"invalid redact_patterns regex {entry[0]!r}: {exc}") from exc
        if not isinstance(self.redact_patterns, tuple) or any(
            not isinstance(p, tuple) for p in self.redact_patterns
        ):
            object.__setattr__(
                self, "redact_patterns", tuple((str(p), str(r)) for p, r in self.redact_patterns)
            )

    def is_default(self) -> bool:
        return self == _DEFAULT

    def redact(self, text: str) -> str:
        """Apply declared redaction patterns in order."""
        out = text
        for pattern, replacement in self.redact_patterns:
            out = re.sub(pattern, replacement, out)
        return out

    def to_json(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "min_kept_turns": self.min_kept_turns,
            "allow_system_injections": self.allow_system_injections,
            "allow_synthetic_turns": self.allow_synthetic_turns,
            "allow_synthetic_tools": self.allow_synthetic_tools,
            "redact_patterns": [[p, r] for p, r in self.redact_patterns],
            "compact_tool_outputs": self.compact_tool_outputs,
            "handoff": self.handoff,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> ContextPolicy:
        if not data:
            return _DEFAULT
        patterns = tuple((str(pair[0]), str(pair[1])) for pair in data.get("redact_patterns", ()))
        return cls(
            window=data.get("window", "all"),
            min_kept_turns=data.get("min_kept_turns", 1),
            allow_system_injections=data.get("allow_system_injections", True),
            allow_synthetic_turns=data.get("allow_synthetic_turns", False),
            allow_synthetic_tools=data.get("allow_synthetic_tools", False),
            redact_patterns=patterns,
            compact_tool_outputs=data.get("compact_tool_outputs", False),
            handoff=data.get("handoff", "inherit"),
        )


_DEFAULT = ContextPolicy()


@contextlib.contextmanager
def active_marks() -> Iterator[None]:
    """Install a fresh run-local registry for ``mark_context``."""
    token = _MARKS.set({})
    try:
        yield
    finally:
        _MARKS.reset(token)


@contextlib.contextmanager
def context_op(reason: str = "custom") -> Iterator[None]:
    """Scope an intentional programmatic context edit with an explicit reason."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("context_op reason must be a nonempty string")
    token = _ACTIVE_OP.set(reason)
    try:
        yield
    finally:
        _ACTIVE_OP.reset(token)


def current_context_op() -> str | None:
    """The reason of the enclosing ``context_op(...)`` block, if any."""
    return _ACTIVE_OP.get()


def mark_context(items: T, *, reason: str = "custom") -> T:
    """Explicitly annotate one or more context items as intentionally transformed by the
    application. Returns ``items`` unchanged so it can be used inline."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("mark_context reason must be a nonempty string")
    marks = _MARKS.get()
    targets: Iterable[Any]
    if isinstance(items, (list, tuple, set, frozenset)):
        targets = items
    else:
        targets = (items,)
    for item in targets:
        if marks is not None:
            marks[id(item)] = (reason, item)
        extra = getattr(item, "extra", None)
        if isinstance(extra, dict):
            extra["earful_context_op"] = reason
    return items


def context_op_of(item: Any) -> str | None:
    """The declared ``context_op`` reason attached to ``item``, or active in scope, if any."""
    marks = _MARKS.get()
    if marks is not None:
        entry = marks.get(id(item))
        if entry is not None:
            return entry[0]
    extra = getattr(item, "extra", None)
    if isinstance(extra, dict):
        reason = extra.get("earful_context_op")
        if isinstance(reason, str):
            return reason
    return _ACTIVE_OP.get()


__all__ = [
    "ContextPolicy",
    "active_marks",
    "context_op",
    "context_op_of",
    "current_context_op",
    "mark_context",
]
