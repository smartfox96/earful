"""Run an unmodified Pipecat ``run_bot(transport, runner_args)`` entrypoint inside
``VirtualTransport`` with single-seam ``WorkerRunner`` / ``PipelineWorker`` interception."""

from __future__ import annotations

import asyncio
import importlib
import inspect
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any

from pipecat.frames.frames import EndFrame
from pipecat.pipeline.worker import PipelineWorker
from pipecat.workers.runner import WorkerRunner

from ..core.search import CaseRefused
from ..core.timebase import to_us
from ..scripted.ceilings import cancel
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.activity import Observed
from ..scripted.parties.realtime import ScriptedRealtimeServer
from . import seams
from .case import Case
from .clock import VirtualClock
from .config import _header
from .container import (
    FakeRunnerArguments,
    VirtualEnv,
    VirtualTransport,
    virtualize_pipeline,
)
from .memory import Memory, summarize
from .providers import SAMPLE_RATE
from .realtime import PipecatRealtimeBridge
from .worker import Tap, _Scripted, attach_pipeline_error, attach_summary_guard


def _resolve_entrypoint(entrypoint: Callable[..., Any] | str) -> Callable[..., Any]:
    if not isinstance(entrypoint, str):
        return entrypoint
    module_name, sep, attr = entrypoint.partition(":")
    if not sep or not module_name or not attr:
        raise CaseRefused(f"entrypoint must be named as module:function, got {entrypoint!r}")
    try:
        target = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise CaseRefused(f"cannot import entrypoint {entrypoint!r}: {exc}") from exc
    if not callable(target):
        raise CaseRefused(f"entrypoint {entrypoint!r} is not callable")
    return target


def _call_entrypoint(
    entry_fn: Callable[..., Any],
    transport: VirtualTransport,
    runner_args: FakeRunnerArguments,
) -> Any:
    """Call ``entry_fn`` with ``(transport,)`` or ``(transport, runner_args)`` by signature."""
    params = list(inspect.signature(entry_fn).parameters.values())
    positional = [
        p
        for p in params
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
    if not has_varargs and len(positional) == 1:
        return entry_fn(transport)
    return entry_fn(transport, runner_args)


def _find_pipeline_worker(runner: WorkerRunner, worker: Any) -> PipelineWorker:
    if isinstance(worker, PipelineWorker):
        return worker
    for candidate in seams.runner_workers(runner):
        if isinstance(candidate, PipelineWorker):
            return candidate
    raise CaseRefused("entrypoint did not register a PipelineTask or PipelineWorker with runner")


async def start_entrypoint(
    case: Case,
    run: RunContext,
    s: _Scripted,
    stack: AsyncExitStack,
) -> RunPorts:
    """Launch ``case.entrypoint`` inside ``VirtualEnv`` + ``VirtualTransport`` up to
    ``WorkerRunner.run()``, virtualize its pipeline in place, and return ``RunPorts``."""
    assert case.entrypoint is not None
    entry_fn = _resolve_entrypoint(case.entrypoint)
    ledger, errors = run.ledger, run.errors

    transport = VirtualTransport(s.user, s.output, session_id=case.session_id)
    runner_args = FakeRunnerArguments(
        body=dict(case.runner_args_body),
        session_id=case.session_id,
    )

    captured: dict[str, Any] = {}
    ready = asyncio.Event()
    proceed = asyncio.Event()
    loop = asyncio.get_running_loop()
    ended: asyncio.Future[Ended] = loop.create_future()

    async def _on_run(
        runner: WorkerRunner, orig_run: Any, worker: Any = None, *, auto_end: bool = True
    ) -> None:
        pipeline_worker = _find_pipeline_worker(runner, worker)
        early_eou = {
            k: v for k, v in run.declared_faults("turn.early_eou").items() if v is not None
        }
        late_eou = {k: v for k, v in run.declared_faults("turn.late_eou").items() if v is not None}
        vp = virtualize_pipeline(
            pipeline_worker,
            user_input=s.user,
            stt=s.stt,
            model=s.model,
            voice=s.voice,
            output=s.output,
            default_vad_start=case.vad_start_secs,
            default_vad_stop=case.vad_stop_secs,
            ledger=ledger,
            early_eou=early_eou,
            late_eou=late_eou,
        )
        tap = Tap(ledger)
        seams.append_to_pipeline(seams.worker_pipeline(pipeline_worker), tap)
        seams.configure_worker(
            pipeline_worker,
            clock=VirtualClock() if run.virtual else None,
            sample_rate=SAMPLE_RATE,
        )
        attach_summary_guard(vp.assistant, s.witness)
        attach_pipeline_error(pipeline_worker, s.witness, ledger, errors, run.warnings)

        rt_server: ScriptedRealtimeServer | None = None
        if vp.realtime_service is not None:

            def _int_faults(of: str) -> dict[int, int]:
                return {k: v for k, v in run.declared_faults(of).items() if v is not None}

            rt_server = ScriptedRealtimeServer(
                ledger,
                case.policy,
                errors,
                case.speeches,
                run.origin,
                sample_rate=SAMPLE_RATE,
                seconds_per_letter=case.seconds_per_letter,
                tts_ttfb=case.tts_ttfb,
                ttft_us=run.declared_us("llm.ttft"),
                duration_us=run.declared_us("llm.duration"),
                ttfb_us=run.declared_us("tts.ttfb"),
                trailing_interim=_int_faults("stt.trailing_interim"),
                revise=_int_faults("stt.revise"),
                reconnect_delay=_int_faults("tts.reconnect_delay"),
                early_eou=early_eou,
                late_eou=late_eou,
                vad_min_speech_us=to_us(vp.vad_start_secs),
                vad_min_silence_us=to_us(vp.vad_stop_secs),
            )
            bridge = PipecatRealtimeBridge(
                vp.realtime_service, rt_server, run.origin, run.disconnected, s.witness
            )
            bridge.install()
            bridge.witness_tools(seams.advertised_tools(vp.context))
            s.output.set_table(rt_server.table)
            captured["rt_server"] = rt_server
        else:
            seams.check_service(s.model)
            s.model.witness_tools(seams.advertised_tools(vp.context))
        header = _header(
            case,
            s.witness.names,
            vp.options,
            substituted=vp.substituted,
            session_override=vp.session_override,
            vad_override=(vp.vad_start_secs, vp.vad_stop_secs),
            allow_dynamic_tools=True,
        )
        initial_history = summarize(vp.context.get_messages(), {}, None)
        if initial_history:
            header["history"] = initial_history

        memory = Memory(vp.context, errors, s.voice.spoken_for, ledger=ledger)
        memory.seed()
        memory.watch(vp.user, vp.assistant)
        s.model.memory = memory

        async def _on_pipeline_started(_worker: PipelineWorker, _frame: Any) -> None:
            await transport.fire_connected()
            for rtvi in seams.worker_rtvis(pipeline_worker):
                if seams.has_event_handlers(rtvi, "on_client_ready"):
                    await rtvi.set_client_ready()

        pipeline_worker.add_event_handler("on_pipeline_started", _on_pipeline_started)

        captured["worker"] = pipeline_worker
        captured["context"] = vp.context
        captured["header"] = header
        captured["tap"] = tap
        ready.set()
        await proceed.wait()
        if worker is not None:
            await runner.add_workers(worker)
        await orig_run(runner, None, auto_end=auto_end)

    stack.enter_context(VirtualEnv())
    stack.enter_context(seams.patch_runner_run(_on_run))

    async def _run_entry() -> Any:
        result = _call_entrypoint(entry_fn, transport, runner_args)
        if asyncio.iscoroutine(result):
            return await result
        return result

    entry_task: asyncio.Task[Any] = asyncio.create_task(_run_entry())
    ready_task: asyncio.Task[bool] = asyncio.create_task(ready.wait())
    done, _ = await asyncio.wait(
        {ready_task, entry_task}, timeout=case.drain_timeout, return_when=asyncio.FIRST_COMPLETED
    )
    cancel(ready_task)
    if entry_task in done and not ready.is_set():
        exc = entry_task.exception()
        if exc is not None:
            raise exc
        raise CaseRefused(
            "entrypoint returned without calling PipelineRunner.run() or WorkerRunner.run()"
        )
    if not ready.is_set():
        cancel(entry_task)
        raise CaseRefused(
            f"entrypoint did not call PipelineRunner.run() within {case.drain_timeout:g} s"
        )

    worker: PipelineWorker = captured["worker"]
    context = captured["context"]
    header: dict[str, Any] = captured["header"]
    tap: Tap = captured["tap"]

    def _finished(task: asyncio.Future[Any]) -> None:
        if ended.done():
            return
        if task.cancelled():
            ended.set_result(Ended(ledger.now_us(), "cancelled"))
        elif task.exception() is not None:
            ended.set_exception(task.exception())  # type: ignore[arg-type]
        else:
            ended.set_result(Ended(ledger.now_us(), "the pipeline ended"))

    async def start() -> asyncio.Future[Ended]:
        entry_task.add_done_callback(_finished)
        proceed.set()
        return ended

    async def drain() -> None:
        await worker.queue_frame(EndFrame())

    async def disconnect() -> None:
        await transport.fire_disconnected()
        if not worker.has_finished():
            await worker.cancel()

    def history() -> FinalHistory:
        if s.witness.refusal is not None:
            raise ValueError(s.witness.refusal)
        s.voice.close_all()
        return {
            "read_from": "LLMContext.get_messages",
            "items": summarize(context.get_messages(), s.model.error_results, s.model.memory),
        }

    async def close() -> None:
        if not entry_task.done():
            await worker.cancel()
            await asyncio.wait({entry_task}, timeout=case.drain_timeout)
            if not entry_task.done():
                cancel(entry_task)
                if not errors:
                    errors.append(f"the pipeline did not stop within {case.drain_timeout:g} s")
        run.stamp_errors = s.output.stamp_errors

    rt_server_active: ScriptedRealtimeServer | None = captured.get("rt_server")
    if rt_server_active is not None:
        input_sched: Any = rt_server_active.schedule
        parties: dict[str, Any] = {
            "the scripted user is still to speak": rt_server_active.schedule,
            "the realtime model is answering": rt_server_active.activity,
            "the pipeline holds the user's turn open": Observed(lambda: tap.user_speaking),
            "the output is playing": Observed(lambda: s.output.playing),
        }
    else:
        input_sched = s.stt.script
        parties = {
            "the scripted user is still to speak": s.stt.script,
            "the scripted user is speaking": s.user.activity,
            "the model is answering": s.model.activity,
            "the voice is synthesizing": s.voice.activity,
            "the pipeline holds the user's turn open": Observed(lambda: tap.user_speaking),
            "the output is playing": Observed(lambda: s.output.playing),
        }

    return RunPorts(
        config=lambda: header,
        start=start,
        input=input_sched,
        parties=parties,
        running=s.witness.running,
        drain=drain,
        disconnect=disconnect,
        history=history,
        close=close,
    )


__all__ = ["start_entrypoint"]
