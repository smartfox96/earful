"""Access to framework internals used by the Pipecat adapter."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.metrics.metrics import LLMTokenUsage
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators import async_tool_messages
from pipecat.processors.aggregators.llm_context import NOT_GIVEN
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.processors.frameworks.rtvi.processor import RTVIProcessor
from pipecat.services.llm_service import LLMService
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.utils.base_object import BaseObject
from pipecat.workers.runner import WorkerRunner

from ..scripted.parties.model import ToolSpec


@contextmanager
def invoke_handlers(witness: Callable[[BaseObject, str, Any], Any]) -> Iterator[None]:
    invoke = BaseObject._run_handler

    async def run(obj: BaseObject, name: str, handler: Any, *args: Any, **kwargs: Any) -> None:
        await invoke(obj, name, witness(obj, name, handler), *args, **kwargs)

    with patch.object(BaseObject, "_run_handler", run):
        yield


@contextmanager
def patch_runner_run(on_run: Callable[..., Awaitable[None]]) -> Iterator[None]:
    """Intercept ``WorkerRunner.run`` (shared by ``PipelineRunner``)."""
    orig_run = WorkerRunner.run

    async def patched_run(self: WorkerRunner, worker: Any = None, *, auto_end: bool = True) -> None:
        await on_run(self, orig_run, worker, auto_end=auto_end)

    if PipelineRunner.run is WorkerRunner.run:
        with patch.object(WorkerRunner, "run", patched_run):
            yield
    else:
        orig_pipeline_run = PipelineRunner.run

        async def patched_pipeline_run(
            self: PipelineRunner, worker: Any = None, *, auto_end: bool = True
        ) -> None:
            await on_run(self, orig_pipeline_run, worker, auto_end=auto_end)

        with (
            patch.object(WorkerRunner, "run", patched_run),
            patch.object(PipelineRunner, "run", patched_pipeline_run),
        ):
            yield


def field(obj: object, name: str, default: Any = None) -> Any:
    """Read an optional attribute from a framework object."""
    return getattr(obj, name, default)


def runner_workers(runner: WorkerRunner) -> list[Any]:
    """Workers already registered on ``runner`` via ``add_workers``."""
    entries = getattr(runner, "_entries", {})
    return [entry.worker for entry in entries.values()]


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
    """Attach Earful's clock, disable idle timeout, and match output sample rate."""
    if clock is not None:
        worker._clock = clock
    worker._idle_timeout_secs = None
    params = getattr(worker, "_params", None)
    if params is not None:
        params.audio_out_sample_rate = sample_rate


def replace_in_pipeline(pipeline: Pipeline, old: FrameProcessor, new: FrameProcessor) -> bool:
    """Replace ``old`` with ``new`` anywhere inside ``pipeline`` (including nested pipelines)."""
    processors = getattr(pipeline, "_processors", None)
    if not isinstance(processors, list):
        return False
    for index, proc in enumerate(processors):
        if proc is old:
            processors[index] = new
            pipeline._link_processors()  # type: ignore[no-untyped-call]
            return True
        if isinstance(proc, Pipeline) and replace_in_pipeline(proc, old, new):
            return True
    return False


def insert_after_in_pipeline(
    pipeline: Pipeline, anchor: FrameProcessor, new: FrameProcessor
) -> bool:
    """Insert ``new`` immediately after ``anchor`` inside ``pipeline`` (including nested)."""
    processors = getattr(pipeline, "_processors", None)
    if not isinstance(processors, list):
        return False
    for index, proc in enumerate(processors):
        if proc is anchor:
            processors.insert(index + 1, new)
            pipeline._link_processors()  # type: ignore[no-untyped-call]
            return True
        if isinstance(proc, Pipeline) and insert_after_in_pipeline(proc, anchor, new):
            return True
    return False


def append_to_pipeline(pipeline: Pipeline, processor: FrameProcessor) -> None:
    """Insert ``processor`` immediately before ``pipeline``'s sink and relink."""
    processors = getattr(pipeline, "_processors", None)
    if not isinstance(processors, list) or len(processors) < 2:
        raise ValueError("pipeline has no source/sink list to append to")
    processors.insert(-1, processor)
    pipeline._link_processors()  # type: ignore[no-untyped-call]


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


def has_event_handlers(obj: BaseObject, name: str) -> bool:
    """Whether ``obj`` has any handlers registered for ``name``."""
    entry = getattr(obj, "_event_handlers", {}).get(name)
    return bool(entry is not None and entry.handlers)


def tts_text_transforms(tts: Any) -> list[tuple[Any, Any]]:
    """Text transformers attached to a ``TTSService``."""
    return list(getattr(tts, "_text_transforms", []))


def copy_llm_functions(src: LLMService, dst: LLMService) -> None:
    """Transfer user-registered function entries from ``src`` onto ``dst``."""
    src_funcs = getattr(src, "_functions", {})
    src_cancel = cancel_tools(src)
    dst_funcs = registered(dst)
    for name, item in src_funcs.items():
        if name in src_cancel:
            continue
        dst_funcs[name] = item


def virtualize_vad(user: Any) -> tuple[Any | None, float | None, float | None]:
    """Read and disable ``vad_analyzer`` and ``_vad_controller`` on an ``LLMUserAggregator``."""
    params = aggregator_params(user)
    vad = getattr(params, "vad_analyzer", None)
    if vad is None:
        return None, None, None
    vad_params = getattr(vad, "params", None)
    start_secs = getattr(vad_params, "start_secs", None)
    stop_secs = getattr(vad_params, "stop_secs", None)
    params.vad_analyzer = None
    user._vad_controller = None
    return vad, start_secs, stop_secs


def turn_analyzer_strategies(user: Any) -> list[TurnAnalyzerUserTurnStopStrategy]:
    """All ``TurnAnalyzerUserTurnStopStrategy`` stop strategies on ``user``."""
    strategies = turn_controller(user).user_turn_strategies
    return [s for s in (strategies.stop or []) if isinstance(s, TurnAnalyzerUserTurnStopStrategy)]


def replace_turn_analyzer(strategy: TurnAnalyzerUserTurnStopStrategy, analyzer: Any) -> Any:
    """Replace ``strategy._turn_analyzer`` with ``analyzer`` and return the previous one."""
    previous = _setting(strategy, "_turn_analyzer")
    strategy._turn_analyzer = analyzer
    return previous


def is_realtime_llm(processor: object) -> bool:
    """Whether ``processor`` is a Pipecat speech-to-speech realtime LLM service."""
    return isinstance(processor, LLMService) and any(
        cls.__module__.startswith("pipecat.services.")
        and cls.__name__.endswith(("RealtimeLLMService", "LiveLLMService"))
        for cls in type(processor).__mro__
    )


def is_openai_realtime_llm(processor: object) -> bool:
    """Whether ``processor`` is ``OpenAIRealtimeLLMService`` (or a subclass)."""
    return isinstance(processor, LLMService) and any(
        cls.__module__.startswith("pipecat.services.openai.realtime")
        and cls.__name__ == "OpenAIRealtimeLLMService"
        for cls in type(processor).__mro__
    )


def realtime_turn_detection_disabled(service: Any) -> bool:
    """Whether ``OpenAIRealtimeLLMService`` has server-side turn detection disabled."""
    fn = getattr(service, "_is_turn_detection_disabled", None)
    return bool(fn()) if callable(fn) else False


def attach_realtime_transport(
    service: Any,
    connect_fn: Callable[[], Awaitable[None]],
    disconnect_fn: Callable[[], Awaitable[None]],
) -> None:
    """Replace WebSocket ``_connect`` and ``_disconnect`` on ``OpenAIRealtimeLLMService``."""
    service._connect = connect_fn
    service._disconnect = disconnect_fn


def install_realtime_websocket(service: Any, ws: Any) -> None:
    """Bind an in-memory WebSocket onto ``OpenAIRealtimeLLMService`` and start its receive task."""
    service._websocket = ws
    service._receive_task = service.create_task(service._receive_task_handler())


async def teardown_realtime_websocket(service: Any) -> None:
    """Cleanly stop an in-memory WebSocket and receive task on ``OpenAIRealtimeLLMService``."""
    service._disconnecting = True
    service._api_session_ready = False
    ws = getattr(service, "_websocket", None)
    service._websocket = None
    if ws is not None:
        await ws.close()
    task = getattr(service, "_receive_task", None)
    service._receive_task = None
    if task is not None:
        await service.cancel_task(task, timeout=1.0)
    service._disconnecting = False


def zero_realtime_handoff_delay(user_agg: Any) -> None:
    """Eliminate the default 1.0 s STT p99 wait on realtime handoff flushes."""
    if hasattr(user_agg, "_ttfs_p99_latency"):
        user_agg._ttfs_p99_latency = 0.0


def service_model(service: object) -> str | None:
    """Best-effort model identifier for a Pipecat service or analyzer."""
    settings = getattr(service, "settings", None)
    model = getattr(settings, "model", None)
    if isinstance(model, str) and model:
        return model
    model = getattr(service, "model_name", None) or getattr(service, "_model_name", None)
    return model if isinstance(model, str) and model else None


def _setting(of: object, name: str) -> Any:
    try:
        return getattr(of, name)
    except AttributeError:
        raise ValueError(
            f"this pipecat-ai release keeps {type(of).__name__}.{name} where Earful cannot "
            "read it, so the run's header could not state it"
        ) from None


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


def schema_handlers(tools: Any) -> list[Any]:
    return [tool for tool in getattr(tools, "standard_tools", ()) if getattr(tool, "handler", None)]


def external_summary_model(params: object, override: object | None) -> bool:
    config = getattr(params, "auto_context_summarization_config", None)
    summary = override or getattr(config, "summary_config", None)
    return getattr(summary, "llm", None) is not None


def summaries_enabled(params: object) -> bool:
    return bool(getattr(params, "enable_auto_context_summarization", False))


PRIVATE = ("_functions", "_sync_registered_tool_handlers")


def service_member(service: Any, name: str) -> Any:
    try:
        return getattr(service, name)
    except AttributeError:
        raise ValueError(
            f"this pipecat-ai release keeps LLMService.{name} where Earful cannot read it, "
            "so the functions the bot registers could not be witnessed"
        ) from None


def check_service(service: Any) -> None:
    cancel_tools(service)
    for name in PRIVATE:
        service_member(service, name)


def registered(service: Any) -> Any:
    return service_member(service, "_functions")


def cancel_tools(service: Any) -> Any:
    if hasattr(service, "_extension_tool_names"):  # 1.17 moved cancellation into extensions
        return service_member(service, "_extension_tool_names")
    return service_member(service, "_cancel_tool_names")


def sync_handlers(service: Any, advertised: Any) -> None:
    service_member(service, "_sync_registered_tool_handlers")(advertised)


def extensions(service: Any) -> list[str]:
    """The names of the LLM extensions attached to a service, on releases that have them."""
    held = getattr(getattr(service, "settings", None), "extensions", None)
    return [type(one).__name__ for one in held] if isinstance(held, list) else []


def context_id(frame: Any) -> str | None:
    """The voice context a text frame was spoken in, if it was."""
    return getattr(frame, "context_id", None)


def advertised_tools(context: Any) -> Any:
    return getattr(context, "tools", None)


def declared_functions(reader: Any) -> list[str]:
    cancel: set[str] = cancel_tools(reader)
    return [
        name
        for name in getattr(reader, "_functions", {})
        if name is not None and name not in cancel
    ]


def tool_expects_reply(result: Any, properties: Any) -> bool:
    """Whether Pipecat runs the LLM after ``result_callback(result, properties=properties)``."""
    if result is None:
        return False
    if properties is not None:
        return getattr(properties, "run_llm", None) is not False
    return True


_CANCELLED_ASYNC = async_tool_messages.parse_message(
    async_tool_messages.build_cancelled_message("")
)


def is_cancelled_async_payload(deferred: Any) -> bool:
    """Whether a parsed async-tool payload represents a cancelled async function call."""
    if deferred is None or _CANCELLED_ASYNC is None:
        return False
    return bool(
        getattr(deferred, "kind", None) == _CANCELLED_ASYNC.kind
        and getattr(deferred, "result", None) == _CANCELLED_ASYNC.result
        and getattr(deferred, "description", None) == _CANCELLED_ASYNC.description
    )


def offered_tool_specs(context: Any) -> dict[str, ToolSpec] | None:
    """Build ``ToolSpec`` entries from ``context.tools``, or ``None`` when ``NOT_GIVEN``."""
    tools = getattr(context, "tools", NOT_GIVEN)
    if tools is NOT_GIVEN or tools is None or not isinstance(tools, ToolsSchema):
        return None
    specs: dict[str, ToolSpec] = {}
    for entry in tools.standard_tools:
        if isinstance(entry, DirectFunctionWrapper):
            schema = entry.to_function_schema()
            specs[schema.name] = ToolSpec(
                name=schema.name,
                properties=frozenset(schema.properties),
                required=frozenset(schema.required),
            )
        else:
            name = getattr(entry, "name", None)
            if isinstance(name, str):
                props = getattr(entry, "properties", None)
                req = getattr(entry, "required", ())
                specs[name] = ToolSpec(
                    name=name,
                    properties=frozenset(props) if props is not None else None,
                    required=frozenset(req or ()),
                )
    return specs


def context_tool_choice(context: Any) -> Any:
    """Read ``context.tool_choice``, normalizing ``NOT_GIVEN`` to ``None``."""
    choice = getattr(context, "tool_choice", NOT_GIVEN)
    return None if choice is NOT_GIVEN else choice


def token_usage(input_tokens: int, output_tokens: int) -> LLMTokenUsage:
    """Build ``LLMTokenUsage`` for Pipecat LLM usage metrics."""
    return LLMTokenUsage(
        prompt_tokens=input_tokens,
        completion_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )
