"""Run state and ``run.start`` / ``run.end`` ledger framing for the scripted kernel."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ...core import case as cases
from ...core.backend import EffectBackend
from ...core.ledger import WITNESSES, Ledger
from ..case import Case
from ..timing import WorldOrigin
from .pending import left_running
from .ports import Ended
from .raised import Raised


@dataclass
class RunContext:
    ledger: Ledger
    virtual: bool
    errors: list[str]
    backend: EffectBackend
    declared_us: Callable[[str], dict[int, int]]
    declared_faults: Callable[[str], dict[int, int | None]]
    origin: WorldOrigin
    disconnected: asyncio.Event
    allow_app_errors: tuple[str, ...] = ()
    raised: Raised = field(init=False)
    warnings: list[str] = field(default_factory=list)
    stamp_errors: int = 0
    underruns: int = 0
    executor_calls: int | None = None
    stalled: bool = False
    stalled_reason: str | None = None

    def __post_init__(self) -> None:
        self.raised = Raised(self.ledger, self.errors, allow=self.allow_app_errors)


def record_start(
    context: RunContext,
    case: Case,
    seed: int,
    framework: dict[str, str],
    scenario: dict[str, Any],
) -> None:
    """Append the ``run.start`` ledger event."""
    # A1 needs the recording runtime's write order when an HTTP write ties a retirement.
    ordering = {}
    if case.http and any(speech.retires for speech in case.speeches):
        ordering["aiohttp_eager_writes"] = sys.version_info >= (3, 12)
    context.ledger.append(
        "harness",
        "run.start",
        case=case.name,
        seed=seed,
        framework=framework,
        witnesses=list(WITNESSES),
        clock="virtual" if context.virtual else "real",
        scenario=scenario,
        contracts=case.contracts,
        **ordering,
    )


def record_end(
    context: RunContext,
    loop: asyncio.AbstractEventLoop,
    own_end: Ended | None,
) -> None:
    """Append the ``run.end`` ledger event."""
    left = {
        "closed": {"t_us": own_end.t_us, "reason": own_end.reason} if own_end else None,
        "pending": left_running(loop),  # the application's, which may still write
        "unapplied": cases.unapplied(context.ledger.events),
        "stalled": True if context.stalled else None,
        "stalled_reason": context.stalled_reason if context.stalled else None,
    }
    context.ledger.append(
        "harness",
        "run.end",
        stamp_errors=context.stamp_errors,
        executor_calls=context.executor_calls,
        underruns=context.underruns,
        harness_errors=context.errors,
        framework_warnings=len(context.warnings),
        **{name: value for name, value in left.items() if value},
    )


__all__ = ["RunContext", "record_end", "record_start"]
