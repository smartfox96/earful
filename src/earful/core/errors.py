"""Marks for exceptions Earful raises on purpose, distinct from unexpected crashes."""

from __future__ import annotations

import contextlib
from typing import TypeVar

ERROR_MARKS = (
    "refused",
    "backend_fault",
    "provider_fault",
    "script_missing",
    "contract_failure",
    "harness_limit",
)

_ATTR = "_earful_mark"

_ExcT = TypeVar("_ExcT", bound=BaseException)


def mark(exc: _ExcT, kind: str) -> _ExcT:
    """Attach an Earful mark to ``exc`` if it does not already carry one, and return it."""
    if kind not in ERROR_MARKS:
        raise ValueError(f"unknown earful error mark {kind!r}")
    if getattr(exc, _ATTR, None) is None:
        with contextlib.suppress(AttributeError):
            setattr(exc, _ATTR, kind)
    return exc


def error_mark(exc: BaseException) -> str | None:
    """The Earful mark carried by ``exc`` or its class, or ``None`` for an unmarked error."""
    found = getattr(exc, _ATTR, None)
    if isinstance(found, str):
        return found
    declared = getattr(type(exc), "earful_mark", None)
    return declared if isinstance(declared, str) else None


def safe_str(exc: BaseException) -> str:
    """``str(exc)``, falling back to its type name if ``__str__`` itself raises."""
    try:
        return str(exc)
    except Exception:  # noqa: BLE001 - defensive fallback if __str__ raises
        return f"<{type(exc).__name__} whose __str__ raised>"


__all__ = ["ERROR_MARKS", "error_mark", "mark", "safe_str"]
