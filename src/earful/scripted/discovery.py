"""Observe registrations while a scaffold boots the application's entrypoint."""

from __future__ import annotations

import sys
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
        why = " ".join(str(exc).split())
        if writes:
            raise ValueError(f"could not discover writes during entrypoint startup: {why}") from exc
        print(
            f"earful: warning: startup stopped before tool discovery completed "
            f"({type(exc).__name__}: {why})",
            file=sys.stderr,
        )
    finally:
        observe.reset(token)
