"""Run an unmodified Pipecat ``run_bot(transport, runner_args)`` entrypoint inside
``VirtualTransport`` with single-seam ``WorkerRunner`` / ``PipelineWorker`` interception."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any

from pipecat.pipeline.worker import PipelineWorker
from pipecat.workers.runner import WorkerRunner

from ..core.search import CaseRefused
from ..core.semantic_vad import parse_turn_detection
from ..core.timebase import to_us
from ..scripted.case import check_intent_tools
from ..scripted.entrypoint import await_ready, call_guarded, resolve_entrypoint
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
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
from .worker import (
    ScriptedServices,
    Tap,
    attach_pipeline_error,
    attach_summary_guard,
    worker_ports,
)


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
        if positional[0].name == "runner_args":
            return entry_fn(runner_args)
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
    s: ScriptedServices,
    stack: AsyncExitStack,
) -> RunPorts:
    """Launch ``case.entrypoint`` inside ``VirtualEnv`` + ``VirtualTransport`` up to
    ``WorkerRunner.run()``, virtualize its pipeline in place, and return ``RunPorts``."""
    assert case.entrypoint is not None
    entry_fn = resolve_entrypoint(case.entrypoint)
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
        vp = virtualize_pipeline(
            pipeline_worker,
            registrations=registrations,
            user_input=s.user,
            stt=s.stt,
            model=s.model,
            voice=s.voice,
            output=s.output,
            default_vad_start=case.vad_start_secs,
            default_vad_stop=case.vad_stop_secs,
            default_speech_timeout=case.user_speech_timeout,
            word_timestamps=case.tts_word_timestamps,
            ledger=ledger,
            early_eou=s.faults.early_eou,
            late_eou=s.faults.late_eou,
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
            seams.ensure_fresh_loop(vp.realtime_service)
            td_spec = parse_turn_detection(vp.realtime_service.settings.session_properties)
            if td_spec is not None and td_spec.mode == "semantic_vad":
                vp.options["realtime_turn_detection"] = td_spec.to_json()
            rt_server = ScriptedRealtimeServer(
                ledger,
                case.policy,
                errors,
                case.timed_speeches,
                run.origin,
                faults=s.faults,
                sample_rate=SAMPLE_RATE,
                seconds_per_letter=case.seconds_per_letter,
                tts_ttfb=case.tts_ttfb,
                tts_synthesis_rate=case.tts_synthesis_rate,
                vad_min_speech_us=to_us(vp.vad_start_secs),
                vad_min_silence_us=to_us(vp.vad_stop_secs),
                turn_detection=td_spec,
            )
            bridge = PipecatRealtimeBridge(
                vp.realtime_service,
                rt_server,
                run.origin,
                run.disconnected,
                s.witness,
                context=vp.context,
            )
            bridge.install(registrations)
            s.output.set_table(rt_server.table)
            captured["rt_server"] = rt_server
        else:
            s.model.witness_tools(seams.advertised_tools(vp.context))
        header = _header(
            case,
            s.witness.names,
            vp.options,
            word_timestamps=s.voice.word_timestamps,
            substituted=vp.substituted,
            carried=vp.carried,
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

    registrations = stack.enter_context(seams.tap_llm_registrations(s.model))
    stack.enter_context(VirtualEnv())
    stack.enter_context(seams.patch_runner_run(_on_run))

    async def _run_entry() -> Any:
        return await call_guarded(_call_entrypoint, entry_fn, transport, runner_args)

    entry_task: asyncio.Task[Any] = asyncio.create_task(_run_entry())
    await await_ready(
        entry_task,
        ready,
        timeout=case.drain_timeout,
        not_called="entrypoint returned without calling PipelineRunner.run() or WorkerRunner.run()",
        timed_out=f"entrypoint did not call PipelineRunner.run() within {case.drain_timeout:g} s",
    )

    worker: PipelineWorker = captured["worker"]
    context = captured["context"]
    header: dict[str, Any] = captured["header"]
    tap: Tap = captured["tap"]

    def _on_entry_done(task: asyncio.Future[Any]) -> None:
        if ended.done():
            return
        if task.cancelled():
            ended.set_result(Ended(ledger.now_us(), "cancelled"))
        elif (exc := task.exception()) is not None:
            run.raised.capture(exc, where="entrypoint")
            ended.set_result(Ended(ledger.now_us(), "entrypoint_error"))
        else:
            ended.set_result(Ended(ledger.now_us(), "completed"))

    async def start() -> asyncio.Future[Ended]:
        entry_task.add_done_callback(_on_entry_done)
        proceed.set()
        return ended

    async def disconnect() -> None:
        await transport.fire_disconnected()
        if not worker.has_finished():
            await worker.cancel()

    def history() -> FinalHistory:
        if s.witness.refusal is not None:
            raise ValueError(s.witness.refusal)
        if not errors and "*" not in s.witness.seen_names:
            check_intent_tools(case, s.witness.seen_names | case.effects.keys())
        s.voice.close_all()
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

    return worker_ports(
        case=case,
        run=run,
        s=s,
        worker=worker,
        tap=tap,
        header=header,
        start=start,
        disconnect=disconnect,
        history=history,
        active_task=lambda: entry_task if not entry_task.done() else None,
        rt_server=captured.get("rt_server"),
    )


__all__ = ["start_entrypoint"]
