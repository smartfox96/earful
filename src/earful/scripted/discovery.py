"""Observe registrations while a scaffold boots the application's entrypoint."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

observe = ContextVar[Callable[..., None] | None]("earful_discovery", default=None)


def dry_boot(
    case: Any, run: Callable[..., Any], collect: Callable[..., None], *, writes: bool
) -> None:
    token = observe.set(collect)
    try:
        run(case, require_valid=False)
    except Exception as exc:
        if writes:
            why = " ".join(str(exc).split())
            raise ValueError(f"could not discover writes during entrypoint startup: {why}") from exc
    finally:
        observe.reset(token)
