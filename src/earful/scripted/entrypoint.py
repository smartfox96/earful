"""Shared entrypoint resolution and startup handshake helpers."""

from __future__ import annotations

import asyncio
import importlib
import inspect
from collections.abc import Callable
from typing import Any

from ..core.search import CaseRefused
from .ceilings import cancel


async def call_guarded(fn: Callable[..., Any], *args: Any) -> Any:
    """Invoke ``fn(*args)``, awaiting if async and converting ``SystemExit`` to ``CaseRefused``."""
    try:
        res = fn(*args)
        if inspect.isawaitable(res):
            return await res
        return res
    except SystemExit as exc:
        raise CaseRefused(f"entrypoint called sys.exit({exc.code!r})") from exc


def resolve_entrypoint(entrypoint: Callable[..., Any] | str) -> Callable[..., Any]:
    """Resolve a callable or ``module:function`` entrypoint reference."""
    if not isinstance(entrypoint, str):
        return entrypoint
    module_name, sep, attr = entrypoint.partition(":")
    if not sep or not module_name or not attr:
        raise CaseRefused(f"entrypoint must be named as module:function, got {entrypoint!r}")
    try:
        target = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError, SyntaxError) as exc:
        raise CaseRefused(f"cannot import entrypoint {entrypoint!r}: {exc}") from exc
    if not callable(target):
        raise CaseRefused(f"entrypoint {entrypoint!r} is not callable")
    return target


async def await_ready(
    entry_task: asyncio.Task[Any],
    ready: asyncio.Event,
    *,
    timeout: float,
    not_called: str,
    timed_out: str,
) -> None:
    """Wait until ``ready`` is set or ``entry_task`` finishes/times out."""
    ready_task: asyncio.Task[bool] = asyncio.create_task(ready.wait())
    done, _ = await asyncio.wait(
        {ready_task, entry_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
    )
    cancel(ready_task)
    if entry_task in done and not ready.is_set():
        exc = entry_task.exception()
        if exc is not None:
            if isinstance(exc, SystemExit):
                raise CaseRefused(f"entrypoint called sys.exit({exc.code!r})") from exc
            raise exc
        raise CaseRefused(not_called)
    if not ready.is_set():
        cancel(entry_task)
        raise CaseRefused(timed_out)


__all__ = ["await_ready", "call_guarded", "resolve_entrypoint"]
