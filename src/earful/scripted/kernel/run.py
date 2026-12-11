"""Drive one case on its chosen clock and record the adapter's observations."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from contextlib import AsyncExitStack
from functools import partial
from typing import TypeVar

from ...core.backend import EffectBackend
from ...core.context_policy import active_marks
from ...core.ledger import Ledger, ledger_hash
from ...core.schema import validity
from ...core.witnessing import failures_into
from .. import patches
from ..case import (
    Case,
    DrainOptions,
    InvalidRun,
    backend_faults,
    declared_delays,
    declared_faults,
    stalls_applied,
)
from ..clock import (
    VirtualTimeLoop,
    left_the_clock,
    now_us,
    patch_report,
    refresh_clock_patches,
    run_real,
    run_virtual,
)
from ..http import virtual_http
from ..result import RunEvidence, RunResult
from ..service_standin import install_effect_targets
from ..timing import WorldOrigin
from .context import RunContext, record_end, record_start
from .lifecycle import drive, within
from .ports import AdapterPorts

REAL_CLOCK_TIMEOUT = 120.0

CaseT = TypeVar("CaseT", bound=Case)
ResultT = TypeVar("ResultT", bound=RunEvidence)


def run(
    case: CaseT,
    seed: int,
    *,
    drain: DrainOptions,
    virtual: bool,
    require_valid: bool,
    framework: dict[str, str],
    validate: Callable[[CaseT, int], None],
    build: AdapterPorts[CaseT],
    result_of: Callable[[RunResult, RunContext], ResultT],
) -> ResultT:
    async def execute() -> ResultT:
        validate(case, seed)
        random.seed(seed)
        loop = asyncio.get_running_loop()
        on_virtual_clock = isinstance(loop, VirtualTimeLoop)
        began_us = 0 if on_virtual_clock else now_us()
        ledger = Ledger(
            now_us if on_virtual_clock else lambda: now_us() - began_us,
            buffer_before_start=True,
        )
        errors = [
            f"{name} reads the wall clock and could not be given the virtual one"
            for name in (patch_report().unpatched if on_virtual_clock else ())
        ]

        delays, faults = partial(declared_delays, case), partial(declared_faults, case)
        backend = EffectBackend(
            ledger,
            mode=case.backend_mode,
            latencies_us=delays("backend.latency"),
            faults=backend_faults(case),
            stalls_applied=stalls_applied(case),
            errors=errors,
        )
        origin = WorldOrigin(ledger)
        context = RunContext(
            ledger,
            on_virtual_clock,
            errors,
            backend,
            delays,
            faults,
            origin,
            asyncio.Event(),
            allow_app_errors=tuple(case.allow_app_errors),
        )
        async with AsyncExitStack() as stack:
            stack.enter_context(patches.scope())  # first in, so the last undone
            stack.enter_context(failures_into(errors))
            stack.enter_context(active_marks())
            stack.enter_context(context.raised.on_loop(loop))
            install_effect_targets(case.effects)
            http = stack.enter_context(virtual_http(case.http, context))
            ports = await stack.enter_async_context(build(case, context))
            if on_virtual_clock:
                for name in refresh_clock_patches():
                    msg = f"{name} reads the wall clock and could not be given the virtual one"
                    if msg not in errors:
                        errors.append(msg)
            record_start(context, case, seed, framework, ports.config())
            http.flush_pre_start()
            bound = 3 * drain.drain_timeout  # the adapter reports what it waited on within it
            own_end = await drive(case, drain, context, ports)
            try:
                ledger.append("harness", "history.final", **ports.history())
            finally:
                closed, _ = await within(ports.close(), bound)
                if not closed and not errors:
                    errors.append(f"the framework did not close within {bound:g} s")

        context.executor_calls = loop.executor_calls if isinstance(loop, VirtualTimeLoop) else None
        errors += left_the_clock(loop)
        record_end(context, loop, own_end)
        result = RunResult(
            case.name, seed, ledger, ledger_hash(ledger.events), validity(ledger.events), errors
        )
        return result_of(result, context)

    result = (
        run_virtual(
            execute,
            seed=seed,
            inline_default_executor=True,
            ignore_daemon_threads=case.allow_daemon_threads,
        )
        if virtual
        else run_real(execute, timeout=REAL_CLOCK_TIMEOUT, seed=seed)
    )
    if result.invalid and require_valid:
        raise InvalidRun(result.invalid, result)
    return result


__all__ = ["REAL_CLOCK_TIMEOUT", "RunContext", "run"]
