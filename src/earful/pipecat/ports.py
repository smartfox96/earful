"""Bind a Pipecat worker to the run kernel."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.workers.runner import WorkerRunner

from ..core import backend as backends
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
from . import entrypoint as entrypoints
from . import pipeline as pipelines
from . import seams
from .case import Case
from .memory import summarize
from .scaffold import scaffold
from .worker import (
    ScriptedServices,
    build_plan,
    build_scripted,
    finish_callback,
    make_worker,
    worker_ports,
)


def _history(
    case: Case,
    plan: pipelines.Plan,
    context: LLMContext,
    s: ScriptedServices,
    errors: list[str],
) -> FinalHistory:
    """Close the voice, check the turn strategies held, and record the final history."""
    if s.witness.refusal is not None:
        raise ValueError(s.witness.refusal)
    s.voice.close_all()
    timeouts = (case.user_speech_timeout, case.user_turn_stop_timeout)
    # The header states the turn strategies the run began with.
    try:
        now = pipelines.turns(plan.user, *timeouts)
        changed = ", ".join(f"{k} is {v}" for k, v in now.items() if plan.options[k] != v)
    except ValueError as exc:
        changed = str(exc)
    if changed:
        errors.append(f"the pipeline changed its turn strategies during the run: {changed}")
    return {
        "read_from": "LLMContext.get_messages",
        "items": summarize(
            context.get_messages(),
            s.model.error_results,
            s.model.memory,
            cancelled_calls=s.model.cancelled_calls | s.witness.cancelled_call_ids,
            failed_calls=s.witness.failed_call_ids,
        ),
    }


@asynccontextmanager
async def build(case: Case, run: RunContext) -> AsyncIterator[RunPorts]:
    ledger, errors = run.ledger, run.errors
    s = build_scripted(case, run, allow_dynamic_tools=case.entrypoint is not None)
    run.raised.tool_errors = s.witness.exceptions
    wrapped_handlers: dict[tuple[type[object], str, int], Any] = {}

    def _wrap_handler(obj: object, name: str, handler: Any) -> Any:
        key = (type(obj), name, id(handler))
        cached = wrapped_handlers.get(key)
        if cached is not None:
            return cached
        wrapped = run.raised.wrap(handler, where=f"{type(obj).__name__}.{name}")
        wrapped_handlers[key] = wrapped
        return wrapped

    token = backends.install(s.backend)
    try:
        if case.entrypoint is not None:
            async with AsyncExitStack() as stack:
                stack.enter_context(seams.invoke_handlers(_wrap_handler))
                stack.enter_context(seams.observe_tasks(run.raised.capture))
                stack.enter_context(seams.observe_observers(run.raised.capture))
                yield await entrypoints.start_entrypoint(case, run, s, stack)
            return

        context, plan, header = build_plan(case, s, ledger, errors)
        worker, tap = make_worker(plan, s, ledger, errors, run.warnings, run.virtual)
        runner = WorkerRunner(handle_sigint=False)
        loop = asyncio.get_running_loop()
        ended: asyncio.Future[Ended] = loop.create_future()
        running: list[asyncio.Future[None]] = []

        async def start() -> asyncio.Future[Ended]:
            await runner.add_workers(worker)
            running.append(asyncio.ensure_future(runner.run()))
            running[0].add_done_callback(finish_callback(ended, ledger))
            return ended

        with (
            seams.invoke_handlers(_wrap_handler),
            seams.observe_tasks(run.raised.capture),
            seams.observe_observers(run.raised.capture),
        ):
            yield worker_ports(
                case=case,
                run=run,
                s=s,
                worker=worker,
                tap=tap,
                header=header,
                start=start,
                disconnect=worker.cancel,
                history=lambda: _history(case, plan, context, s, errors),
                active_task=lambda: running[0] if running and not ended.done() else None,
            )
    finally:
        backends.uninstall(token)


__all__ = ["build", "scaffold"]
