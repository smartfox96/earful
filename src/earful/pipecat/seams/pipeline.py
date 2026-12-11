"""Pipeline, worker, event, VAD, turn-strategy, and processor-wrapping seams for Pipecat."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.worker import PipelineWorker
from pipecat.pipeline.worker_observer import WorkerObserver
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.processors.frameworks.rtvi.processor import RTVIProcessor
from pipecat.turns import user_stop
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.utils.asyncio.task_manager import TaskManager
from pipecat.utils.base_object import BaseObject
from pipecat.workers.runner import WorkerRunner

from ...scripted import patches

USE_ENTRYPOINT = "use Case(entrypoint=...) to virtualize providers in place"


@contextmanager
def invoke_handlers(witness: Callable[[BaseObject, str, Any], Any]) -> Iterator[None]:
    invoke = BaseObject._run_handler

    async def run(obj: BaseObject, name: str, handler: Any, *args: Any, **kwargs: Any) -> None:
        await invoke(obj, name, witness(obj, name, handler), *args, **kwargs)

    with patches.attribute(BaseObject, "_run_handler", run):
        yield


@contextmanager
def observe_tasks(on_error: Callable[[BaseException, str], Any]) -> Iterator[None]:
    """Observe exceptions that Pipecat's ``TaskManager.create_task`` would otherwise swallow."""
    orig_create = TaskManager.create_task

    def create_task(
        self: TaskManager, coroutine: Any, name: str, context: Any = None
    ) -> asyncio.Task[Any]:
        if not inspect.iscoroutine(coroutine):
            return orig_create(self, coroutine, name, context=context)

        async def watched() -> Any:
            try:
                return await coroutine
            except Exception as exc:
                on_error(exc, f"task {name}")
                raise

        task = orig_create(self, watched(), name, context=context)

        def close_inner(_: asyncio.Task[Any]) -> None:
            if inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED:
                coroutine.close()

        task.add_done_callback(close_inner)
        return task

    with patches.attribute(TaskManager, "create_task", create_task):
        yield


@contextmanager
def observe_observers(on_error: Callable[[BaseException, str], Any]) -> Iterator[None]:
    """Observe exceptions that Pipecat's ``WorkerObserver`` would otherwise swallow."""
    orig_notify = WorkerObserver._notify_observer

    async def notify(self: WorkerObserver, observer: Any, data: Any) -> None:
        try:
            await orig_notify(self, observer, data)
        except Exception as exc:
            on_error(exc, f"observer {type(observer).__name__}")
            raise

    with patches.attribute(WorkerObserver, "_notify_observer", notify):
        yield


@contextmanager
def patch_runner_run(on_run: Callable[..., Awaitable[None]]) -> Iterator[None]:
    """Intercept ``WorkerRunner.run`` (shared by ``PipelineRunner``)."""
    orig_run = WorkerRunner.run

    async def patched_run(self: WorkerRunner, worker: Any = None, *, auto_end: bool = True) -> None:
        await on_run(self, orig_run, worker, auto_end=auto_end)

    if PipelineRunner.run is WorkerRunner.run:
        with patches.attribute(WorkerRunner, "run", patched_run):
            yield
    else:
        orig_pipeline_run = PipelineRunner.run

        async def patched_pipeline_run(
            self: PipelineRunner, worker: Any = None, *, auto_end: bool = True
        ) -> None:
            await on_run(self, orig_pipeline_run, worker, auto_end=auto_end)

        with (
            patches.attribute(WorkerRunner, "run", patched_run),
            patches.attribute(PipelineRunner, "run", patched_pipeline_run),
        ):
            yield


def client_id(client: Any, default: str) -> str:
    """Read the client identifier from a Pipecat transport client dict or object."""
    if isinstance(client, dict):
        return str(client.get("id") or client.get("pc_id") or default)
    return str(getattr(client, "id", None) or getattr(client, "pc_id", None) or default)


def disable_runner_signals(runner: WorkerRunner) -> None:
    """Prevent ``WorkerRunner`` from registering SIGINT/SIGTERM handlers during virtual runs."""
    if hasattr(runner, "_handle_sigint"):
        patches.setattr(runner, "_handle_sigint", False)
    if hasattr(runner, "_handle_sigterm"):
        patches.setattr(runner, "_handle_sigterm", False)


@contextmanager
def patch_create_transport(
    entry_fn: Any,
    make_transport: Callable[[Any, Any], Awaitable[Any]],
) -> Iterator[None]:
    """Patch ``pipecat.runner.utils.create_transport`` and any direct import in ``entry_fn``."""
    from pipecat.runner import utils as runner_utils

    orig = getattr(runner_utils, "create_transport", None)
    with patches.scope():
        patches.setattr(runner_utils, "create_transport", make_transport)
        globs = getattr(entry_fn, "__globals__", None)
        if isinstance(globs, dict) and orig is not None:
            for key, value in list(globs.items()):
                if value is orig:
                    patches.setitem(globs, key, make_transport)
        yield


def extract_transport_vad(
    transport_params: Any,
) -> tuple[Any | None, float | None, float | None, Any | None]:
    """Extract ``(vad_analyzer, start_secs, stop_secs, turn_analyzer)`` from params."""
    if not isinstance(transport_params, dict) or not transport_params:
        return None, None, None, None
    ordered = [
        *(k for k in ("webrtc", "daily") if k in transport_params),
        *(k for k in transport_params if k not in ("webrtc", "daily")),
    ]
    for key in ordered:
        factory = transport_params[key]
        try:
            params = factory() if callable(factory) else factory
        except Exception:  # noqa: BLE001, S112
            continue
        vad = getattr(params, "vad_analyzer", None)
        turn = getattr(params, "turn_analyzer", None)
        if vad is not None or turn is not None:
            vad_params = getattr(vad, "params", None)
            return (
                vad,
                getattr(vad_params, "start_secs", None),
                getattr(vad_params, "stop_secs", None),
                turn,
            )
    return None, None, None, None


def runner_workers(runner: WorkerRunner) -> list[Any]:
    """Workers already registered on ``runner`` via ``add_workers``."""
    entries = getattr(runner, "_entries", {})
    return [entry.worker for entry in entries.values()]


def _setting(of: object, name: str) -> Any:
    try:
        return getattr(of, name)
    except AttributeError:
        raise ValueError(
            f"this pipecat-ai release keeps {type(of).__name__}.{name} where Earful cannot "
            "read it, so the run's header could not state it"
        ) from None


def worker_pipeline(worker: PipelineWorker) -> Pipeline:
    """The outer ``Pipeline`` owned by ``worker``."""
    return _setting(worker, "_pipeline")


def worker_rtvis(worker: PipelineWorker) -> list[Any]:
    """Every ``RTVIProcessor`` attached to ``worker`` or inside its pipeline."""
    found: list[Any] = []
    attached = getattr(worker, "_rtvi", None)
    if attached is not None:
        found.append(attached)

    def _collect(root: FrameProcessor) -> None:
        for proc in root.processors:
            if isinstance(proc, RTVIProcessor) and not any(proc is seen for seen in found):
                found.append(proc)
            _collect(proc)

    _collect(worker_pipeline(worker))
    return found


def configure_worker(worker: PipelineWorker, *, clock: Any | None, sample_rate: int) -> None:
    """For the run: Earful's clock, and the output sample rate the sink plays at."""
    if clock is not None:
        patches.setattr(worker, "_clock", clock)
    params = getattr(worker, "_params", None)
    if params is not None:
        patches.setattr(params, "audio_out_sample_rate", sample_rate)


def _holding(pipeline: Pipeline, member: FrameProcessor) -> Pipeline | None:
    """The plain ``Pipeline`` whose own list holds ``member``, through plain nested pipelines."""
    if type(pipeline) is not Pipeline:
        return None
    processors = getattr(pipeline, "_processors", None)
    if not isinstance(processors, list):
        return None
    if any(proc is member for proc in processors):
        return pipeline
    nested = (_holding(proc, member) for proc in processors if type(proc) is Pipeline)
    return next((found for found in nested if found is not None), None)


def _relinked(pipeline: Pipeline, change: Callable[[list[Any]], None]) -> None:
    """Change ``pipeline``'s processor list for the run and link it again, both ways."""
    patches.after(pipeline._link_processors)
    change(pipeline._processors)
    pipeline._link_processors()  # type: ignore[no-untyped-call]


def replace_in_pipeline(pipeline: Pipeline, old: FrameProcessor, new: FrameProcessor) -> bool:
    """Replace ``old`` with ``new`` for the run, in ``pipeline`` or a pipeline nested in it.
    False when no ``Pipeline`` holds ``old`` in its own list."""
    holder = _holding(pipeline, old)
    if holder is None:
        return False
    _relinked(holder, lambda items: patches.replace(items, old, new))
    return True


def insert_after_in_pipeline(
    pipeline: Pipeline, anchor: FrameProcessor, new: FrameProcessor
) -> bool:
    """Insert ``new`` after ``anchor`` for the run, in ``pipeline`` or one nested in it.
    False when no ``Pipeline`` holds ``anchor`` in its own list."""
    holder = _holding(pipeline, anchor)
    if holder is None:
        return False

    def after_anchor(items: list[Any]) -> None:
        index = next(n for n, proc in enumerate(items) if proc is anchor)
        patches.insert(items, index + 1, new)

    _relinked(holder, after_anchor)
    return True


def append_to_pipeline(pipeline: Pipeline, processor: FrameProcessor) -> None:
    """Insert ``processor`` before ``pipeline``'s sink for the run, and relink."""
    processors = getattr(pipeline, "_processors", None)
    if not isinstance(processors, list) or len(processors) < 2:
        raise ValueError("pipeline has no source/sink list to append to")
    _relinked(pipeline, lambda items: patches.insert(items, len(items) - 1, processor))


def copy_event_handlers(
    src: BaseObject,
    dst: BaseObject,
    *,
    skip: frozenset[str] = frozenset(
        {
            "on_before_process_frame",
            "on_after_process_frame",
            "on_before_push_frame",
            "on_after_push_frame",
        }
    ),
) -> None:
    """Copy registered event handlers from ``src`` to ``dst`` for shared event names."""
    src_handlers = getattr(src, "_event_handlers", {})
    dst_handlers = getattr(dst, "_event_handlers", {})
    for name, entry in src_handlers.items():
        if name in skip or name not in dst_handlers:
            continue
        for handler in list(entry.handlers):
            if handler not in dst_handlers[name].handlers:
                dst.add_event_handler(name, handler)


def register_transport_event(obj: BaseObject, name: str, *, sync: bool = True) -> None:
    """Register an event handler slot on a transport object."""
    obj._register_event_handler(name, sync=sync)


def call_event(obj: BaseObject, name: str, *args: Any) -> Awaitable[None]:
    """Invoke registered handlers for ``name`` on ``obj``."""
    return obj._call_event_handler(name, *args)


async def call_event_adaptive(obj: BaseObject, name: str, *optional_args: Any) -> None:
    """Invoke registered handlers for ``name``, passing ``optional_args`` only if accepted."""
    entry = getattr(obj, "_event_handlers", {}).get(name)
    if entry is None:
        return
    for handler in list(entry.handlers):
        try:
            params = list(inspect.signature(handler).parameters.values())
            accepts_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
            pos = sum(
                1
                for p in params
                if p.kind
                in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            )
            pass_args = optional_args if accepts_varargs else optional_args[: max(0, pos - 1)]
        except (TypeError, ValueError):
            pass_args = ()
        await obj._run_handler(entry.name, handler, *pass_args)


def has_event_handlers(obj: BaseObject, name: str) -> bool:
    """Whether ``obj`` has any handlers registered for ``name``."""
    entry = getattr(obj, "_event_handlers", {}).get(name)
    return bool(entry is not None and entry.handlers)


def virtualize_vad(user: Any) -> tuple[Any | None, float | None, float | None]:
    """Read and disable ``vad_analyzer`` and ``_vad_controller`` on an ``LLMUserAggregator``."""
    params = aggregator_params(user)
    vad = getattr(params, "vad_analyzer", None)
    if vad is None:
        return None, None, None
    vad_params = getattr(vad, "params", None)
    start_secs = getattr(vad_params, "start_secs", None)
    stop_secs = getattr(vad_params, "stop_secs", None)
    patches.setattr(params, "vad_analyzer", None)
    patches.setattr(user, "_vad_controller", None)
    return vad, start_secs, stop_secs


def processor_vad(processor: Any) -> tuple[Any | None, float | None, float | None]:
    """The analyzer a ``VADProcessor`` runs, with its start and stop seconds."""
    vad = getattr(getattr(processor, "_vad_controller", None), "_vad_analyzer", None)
    params = getattr(vad, "params", None)
    return vad, getattr(params, "start_secs", None), getattr(params, "stop_secs", None)


def virtualize_turn_completion(user_agg: Any, fallback_speech_timeout: float) -> str | None:
    params = aggregator_params(user_agg)
    controller = turn_controller(user_agg)
    strategies = controller.user_turn_strategies
    declared = list(strategies.stop or ())
    active = getattr(controller, "_user_turn_stop_strategies", None) or declared
    completion_type = getattr(user_stop, "LLMTurnCompletionUserTurnStopStrategy", ())

    def is_completion(strategy: Any) -> bool:
        return isinstance(strategy, completion_type) or (
            bool(getattr(strategy, "waits_for_inference", False))
            and "TurnCompletion" in type(strategy).__name__
        )

    completion = next((s for s in [*active, *declared] if is_completion(s)), None)
    if completion is None and not getattr(params, "filter_incomplete_user_turns", False):
        return None

    remaining = [s for s in declared if not is_completion(getattr(s, "inner", s))]
    if not remaining:
        remaining.append(
            user_stop.SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=fallback_speech_timeout)
        )
    patches.setattr(strategies, "stop", remaining)
    param_strategies = getattr(params, "user_turn_strategies", None)
    if param_strategies is not None and param_strategies is not strategies:
        param_declared = list(getattr(param_strategies, "stop", None) or ())
        param_remaining = [s for s in param_declared if not is_completion(getattr(s, "inner", s))]
        if not param_remaining:
            param_remaining = list(remaining)
        patches.setattr(param_strategies, "stop", param_remaining)
    resolve = getattr(controller, "_stop_strategies_of", None)
    active_now = resolve(strategies) if resolve else list(remaining)
    patches.setattr(controller, "_user_turn_stop_strategies", active_now)
    if hasattr(params, "filter_incomplete_user_turns"):
        patches.setattr(params, "filter_incomplete_user_turns", False)
    if hasattr(params, "user_turn_completion_config"):
        patches.setattr(params, "user_turn_completion_config", None)
    return (
        type(completion).__name__
        if completion is not None
        else "LLMTurnCompletionUserTurnStopStrategy"
    )


def stop_mode(user: Any) -> str:
    """Return the user aggregator's stop strategy combination mode ('all' or 'first')."""
    params = aggregator_params(user)
    strat_params = getattr(params, "user_turn_strategies_params", None)
    mode = getattr(strat_params, "stop_mode", None)
    val = getattr(mode, "value", mode)
    return str(val) if val is not None else "all"


def set_stop_timeout(user: Any, timeout: float) -> None:
    """Override ``user_turn_stop_timeout`` on an entrypoint's ``LLMUserAggregator``."""
    params = aggregator_params(user)
    patches.setattr(params, "user_turn_stop_timeout", timeout)
    controller = turn_controller(user)
    if hasattr(controller, "_user_turn_stop_timeout"):
        patches.setattr(controller, "_user_turn_stop_timeout", timeout)


def turn_analyzer_strategies(user: Any) -> list[TurnAnalyzerUserTurnStopStrategy]:
    """All ``TurnAnalyzerUserTurnStopStrategy`` stop strategies on ``user``."""
    strategies = turn_controller(user).user_turn_strategies
    return [s for s in (strategies.stop or []) if isinstance(s, TurnAnalyzerUserTurnStopStrategy)]


def replace_turn_analyzer(strategy: TurnAnalyzerUserTurnStopStrategy, analyzer: Any) -> Any:
    """Replace ``strategy._turn_analyzer`` with ``analyzer`` and return the previous one."""
    previous = _setting(strategy, "_turn_analyzer")
    patches.setattr(strategy, "_turn_analyzer", analyzer)
    return previous


def zero_realtime_handoff_delay(user_agg: Any) -> None:
    """Eliminate the default 1.0 s STT p99 wait on realtime handoff flushes."""
    if hasattr(user_agg, "_ttfs_p99_latency"):
        patches.setattr(user_agg, "_ttfs_p99_latency", 0.0)


def aggregator_params(obj: object) -> Any:
    return _setting(obj, "_params")


def turn_controller(obj: object) -> Any:
    return _setting(obj, "_user_turn_controller")


def interruptions_enabled(obj: object) -> Any:
    return _setting(obj, "_enable_interruptions")


def uses_interim(obj: object) -> Any:
    return _setting(obj, "_use_interim")


def speech_timeout(obj: object) -> Any:
    return _setting(obj, "_user_speech_timeout")


def external_summary_model(params: object, override: object | None) -> bool:
    config = getattr(params, "auto_context_summarization_config", None)
    summary = override or getattr(config, "summary_config", None)
    return getattr(summary, "llm", None) is not None


def summaries_enabled(params: object) -> bool:
    return bool(getattr(params, "enable_auto_context_summarization", False))


def wrap_process_frame(
    processor: FrameProcessor,
    make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Replace ``processor.process_frame`` with a wrapper built around the bound original."""
    patches.wrap(processor, "process_frame", make_wrapper)


def wrap_processor_frames(
    processor: FrameProcessor,
    make_process: Callable[[Callable[..., Any]], Callable[..., Any]],
    make_push: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Wrap both ``process_frame`` and ``push_frame`` on ``processor``."""
    patches.wrap(processor, "process_frame", make_process)
    patches.wrap(processor, "push_frame", make_push)
