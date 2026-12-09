"""LLM, TTS, tool-registry, context, and realtime-service seams for Pipecat."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from functools import cache
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.metrics.metrics import LLMTokenUsage
from pipecat.processors.aggregators import async_tool_messages
from pipecat.processors.aggregators.llm_context import NOT_GIVEN
from pipecat.services.llm_service import LLMService
from pipecat.services.tts_service import TTSService

from ...core.search import CaseRefused
from ...scripted import patches
from ...scripted.parties.model import ToolSpec

PRIVATE = ("_functions", "_sync_registered_tool_handlers")


def keep_log_activation(logger: Any) -> None:
    """Put loguru's per-module switches back as they are now when the patch scope closes."""
    patches.keep(logger._core, "activation_list", "activation_none", "enabled")


def tts_text_transforms(tts: Any) -> list[tuple[Any, Any]]:
    """Text transformers attached to a ``TTSService``."""
    return list(getattr(tts, "_text_transforms", []))


def copy_llm_functions(src: LLMService, dst: LLMService) -> None:
    """Give ``dst`` the functions the application registered on ``src``, for the run."""
    cancel = cancel_tools(src)
    functions = registered(dst)
    for name, item in registered(src).items():
        if name not in cancel:
            patches.setitem(functions, name, item)


@cache
def _public_methods(base: type) -> tuple[str, ...]:
    return tuple(
        name
        for name in dir(base)
        if not name.startswith("_") and inspect.isfunction(inspect.getattr_static(base, name))
    )


def _forward(app: object, target: object, base: type) -> None:
    for name in _public_methods(base):
        patches.setattr(app, name, getattr(target, name))


def forward_llm_methods(app_llm: LLMService, target_llm: LLMService) -> None:
    """For the run, every public ``LLMService`` method called on the application's model
    service reaches ``target_llm``: registration, frames, events and side inferences."""
    _forward(app_llm, target_llm, LLMService)


def forward_tts_methods(app_tts: TTSService, target_tts: TTSService) -> None:
    """For the run, every public ``TTSService`` method called on the application's voice
    reaches ``target_tts``."""
    _forward(app_tts, target_tts, TTSService)


def wrap_tool_registration(service: LLMService, on_change: Callable[[], None]) -> None:
    """For the run, call ``on_change`` after each registration change on ``service``."""

    def then_notify(method: Callable[..., Any]) -> Callable[..., Any]:
        def changed(*args: Any, **kwargs: Any) -> Any:
            result = method(*args, **kwargs)
            on_change()
            return result

        return changed

    for name in ("register_function", "register_direct_function", "unregister_function"):
        if callable(getattr(service, name, None)):
            patches.wrap(service, name, then_notify)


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


# The function-call settings an ``LLMService`` keeps, and which run its handlers.
_LLM_SETTINGS = {
    "function_call_timeout_secs": "_function_call_timeout_secs",
    "run_in_parallel": "_run_in_parallel",
    "group_parallel_tools": "_group_parallel_tools",
    "enable_async_tool_cancellation": "_enable_async_tool_cancellation",
}


def carry_llm_settings(app_llm: LLMService, model: LLMService) -> dict[str, Any]:
    """Give ``model`` the function-call settings of ``app_llm`` for the run. Returns those
    the application set to other than the model's own, by their constructor names."""
    carried = {}
    for name, held in _LLM_SETTINGS.items():
        value = service_member(app_llm, held)
        if value != service_member(model, held):
            patches.setattr(model, held, value)
            carried[f"llm.{name}"] = value
    return carried


def gives_word_times(tts: TTSService) -> bool:
    """Whether a voice says when each word starts (``push_text_frames=False``)."""
    return not service_member(tts, "_push_text_frames")


def give_word_times(tts: TTSService) -> None:
    """Make Earful's voice push its text by word times, as the application's does."""
    patches.setattr(tts, "_push_text_frames", False)


def keep_state(service: Any) -> None:
    """Put back every attribute of ``service`` as it is now when the run ends: Pipecat keeps
    a running service's state on it, and the application may run the service again."""
    patches.keep(service, *vars(service))


def ensure_fresh_loop(service: Any) -> None:
    """Refuse a Pipecat processor whose asyncio queues/events already bound to another loop."""
    current = asyncio.get_running_loop()
    for attr in vars(service).values():
        bound = getattr(attr, "_loop", None)
        if bound is not None and bound is not current:
            name = type(service).__name__
            raise CaseRefused(
                f"{name} was reused across runs on a different event loop; "
                "construct Pipecat realtime services inside the entrypoint"
            )


def attach_realtime_transport(
    service: Any,
    connect_fn: Callable[[], Awaitable[None]],
    disconnect_fn: Callable[[], Awaitable[None]],
) -> None:
    """Replace WebSocket ``_connect`` and ``_disconnect`` on ``OpenAIRealtimeLLMService``."""
    patches.setattr(service, "_connect", connect_fn)
    patches.setattr(service, "_disconnect", disconnect_fn)


def install_realtime_websocket(service: Any, ws: Any) -> None:
    """Bind an in-memory WebSocket onto ``OpenAIRealtimeLLMService`` and start its receive task."""
    patches.setattr(service, "_websocket", ws)
    patches.setattr(service, "_receive_task", service.create_task(service._receive_task_handler()))


async def teardown_realtime_websocket(service: Any) -> None:
    """Cleanly stop an in-memory WebSocket and receive task on ``OpenAIRealtimeLLMService``."""
    patches.setattr(service, "_disconnecting", True)
    patches.setattr(service, "_api_session_ready", False)
    ws = getattr(service, "_websocket", None)
    patches.setattr(service, "_websocket", None)
    if ws is not None:
        await ws.close()
    task = getattr(service, "_receive_task", None)
    patches.setattr(service, "_receive_task", None)
    if task is not None:
        await service.cancel_task(task, timeout=1.0)
    patches.setattr(service, "_disconnecting", False)


def service_model(service: object) -> str | None:
    """Best-effort model identifier for a Pipecat service or analyzer."""
    settings = getattr(service, "settings", None)
    model = getattr(settings, "model", None)
    if isinstance(model, str) and model:
        return model
    model = getattr(service, "model_name", None) or getattr(service, "_model_name", None)
    return model if isinstance(model, str) and model else None


def schema_handlers(tools: Any) -> list[Any]:
    return [tool for tool in getattr(tools, "standard_tools", ()) if getattr(tool, "handler", None)]


def service_member(service: Any, name: str) -> Any:
    try:
        return getattr(service, name)
    except AttributeError:
        raise ValueError(
            f"this pipecat-ai release keeps LLMService.{name} where Earful cannot read it, "
            "so the functions the bot registers could not be witnessed"
        ) from None


def check_service(service: Any) -> None:
    from . import PRIVATE as current_private

    cancel_tools(service)
    for name in current_private:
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


def openai_tool_schemas(context: Any) -> list[dict[str, Any]]:
    """Convert the advertised Pipecat functions, including Flow schemas."""
    tools = advertised_tools(context)
    if isinstance(tools, ToolsSchema):
        return [
            {
                "type": "function",
                "function": (
                    entry.to_function_schema()
                    if isinstance(entry, DirectFunctionWrapper)
                    else entry
                ).to_default_dict(),
            }
            for entry in tools.standard_tools
        ]
    return openai_wire_tool_schemas(tools)


def openai_wire_tool_schemas(tools: Any) -> list[dict[str, Any]]:
    """Convert flat Realtime function declarations to Chat Completions functions."""
    if not isinstance(tools, list):
        return []
    schemas = []
    for entry in tools:
        if not isinstance(entry, dict) or entry.get("type") != "function":
            continue
        function = entry.get("function", entry)
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        key: function[key]
                        for key in ("name", "description", "parameters", "strict")
                        if key in function
                    },
                }
            )
    return schemas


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
