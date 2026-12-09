"""Earful records what application code does from inside that code: a tool's call and
result, an HTTP request, a write. A record that fails must not change what the application
sees. The application goes on with its own values, and the run is not evidence."""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import ParamSpec

from .ledger import without_addresses

P = ParamSpec("P")

# The harness errors of the run in progress. Tasks the framework starts inherit it.
_errors: ContextVar[list[str] | None] = ContextVar("earful_witness_errors", default=None)


@contextlib.contextmanager
def failures_into(errors: list[str]) -> Iterator[None]:
    """For a run: a record that fails is one more of ``errors``, its harness errors."""
    token = _errors.set(errors)
    try:
        yield
    finally:
        _errors.reset(token)


def harness_error(message: str) -> None:
    """Make the run in progress invalid, saying why. Outside a run there is none to mark."""
    errors = _errors.get()
    if errors is not None and message not in errors:
        errors.append(message)


def witness(record: Callable[P, None]) -> Callable[P, None]:
    """Decorates each function that records from inside application code, named for the
    event it records (``_tool_returned``). When it raises in a run, the error is a harness
    error of the run, which makes it invalid, and the caller goes on as if it had recorded.
    Outside a run it raises."""

    @functools.wraps(record)
    def guarded(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            record(*args, **kwargs)
        except Exception as exc:
            errors = _errors.get()
            if errors is None:
                raise
            event = record.__name__.strip("_").replace("_", ".", 1)
            said = without_addresses(f"{type(exc).__name__}: {exc}")
            errors.append(f"Earful could not record {event}: {said}")

    return guarded


__all__ = ["failures_into", "harness_error", "witness"]
