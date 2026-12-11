"""LiveKit provider streams, chat, tool, realtime, and room API seams."""

from __future__ import annotations

import contextlib
import dataclasses
import typing
from collections.abc import Callable, Iterator
from typing import Any

import livekit.agents as lk
from livekit.agents import llm as lk_llm
from livekit.agents import stt as lk_stt
from livekit.agents.voice import agent_activity
from livekit.agents.voice.transcription import synchronizer as lk_sync

from ...core.timebase import to_us
from ...core.unicode_alnum import is_alnum
from ...scripted import patches
from ...scripted.parties.model import ToolSpec


def speech_data(text: str) -> lk_stt.SpeechData:
    language: Any = ""
    code = getattr(lk_stt, "LanguageCode", None) or getattr(
        __import__("livekit.agents", fromlist=["LanguageCode"]), "LanguageCode", None
    )
    if code is not None:
        language = code("")
    return lk_stt.SpeechData(text=text, language=language)


def summarize_item(item: Any) -> dict[str, Any]:
    """A chat-context item reduced to the fields contracts care about."""
    out: dict[str, Any] = {"type": item.type, "id": getattr(item, "id", None)}
    if item.type == "message":
        out["role"] = item.role
        out["text"] = item.text_content
        out["interrupted"] = bool(getattr(item, "interrupted", False))
    elif item.type == "function_call":
        out["name"] = item.name
        out["arguments"] = item.arguments
        out["call_id"] = item.call_id
    elif item.type == "function_call_output":
        out["name"] = getattr(item, "name", None)
        out["output"] = item.output
        out["call_id"] = item.call_id
        out["is_error"] = bool(getattr(item, "is_error", False))
    return out


def speech_handle() -> Any:
    """The speech handle the framework is generating or speaking for in this task, if any."""
    return agent_activity._SpeechHandleContextVar.get(None)


def steps(handle: Any) -> int:
    return int(handle.num_steps)


def watch_speech_items(handle: Any, added: Any) -> None:
    handle._add_item_added_callback(added)


def chat_items(handle: Any) -> list[Any]:
    return list(handle.chat_items)


def item_id(item: Any) -> Any:
    return getattr(item, "id", None)


def item_extra(item: Any) -> Any:
    return getattr(item, "extra", None)


def stream_input(stream: Any) -> Any:
    return stream._input_ch


def input_text(stream: Any) -> Any:
    return stream._input_text


def send_event(stream: Any, event: Any) -> None:
    stream._event_ch.send_nowait(event)


def mark_started(stream: Any) -> None:
    if "_mark_started" in dir(stream):
        stream._mark_started()


def hints(fn: Callable[..., Any]) -> dict[str, Any]:
    try:
        return typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001 - unresolvable forward references
        return dict(getattr(fn, "__annotations__", {}))


def reply_required(shown: Any) -> Any:
    return getattr(shown, "reply_required", None)


def is_tool_result(value: Any) -> bool:
    """Whether ``value`` is a LiveKit ``ToolResult`` wrapper."""
    tool_result_cls = getattr(lk_llm, "ToolResult", None)
    return tool_result_cls is not None and isinstance(value, tool_result_cls)


def unwrap_tool_result(value: Any) -> Any:
    """Unwrap a LiveKit ``ToolResult`` wrapper into its underlying ``output`` value."""
    if is_tool_result(value):
        return value.output
    return value


def tool_func(tool: Any) -> Any:
    """Return the underlying callable wrapped by a LiveKit function tool."""
    return tool._func


def tool_instance(tool: Any) -> Any:
    """Return the bound instance of a LiveKit function tool, or ``None`` if unbound."""
    return tool._instance


def is_toolset(tool: Any) -> bool:
    """Whether ``tool`` is a LiveKit ``Toolset`` container."""
    toolset_cls = getattr(lk_llm, "Toolset", None)
    return toolset_cls is not None and isinstance(tool, toolset_cls)


def toolset_refusal(tool: Any) -> str | None:
    """Return a refusal reason for remote/async LiveKit toolsets, or ``None`` if supported."""
    if not is_toolset(tool):
        return None
    cls = type(tool)
    names = {c.__name__ for c in cls.__mro__}
    if "MCPToolset" in names or any(c.__module__.endswith(".mcp") for c in cls.__mro__):
        return (
            f"{cls.__module__}.{cls.__qualname__} reaches an external MCP server over the "
            "network, which Earful does not model; stand in for external tools with "
            "FunctionTool + HttpRoute or Effect"
        )
    try:
        from livekit.agents.llm.async_toolset import AsyncToolset
    except ImportError:
        AsyncToolset = None  # type: ignore[assignment,misc]
    if AsyncToolset is not None and isinstance(tool, AsyncToolset):
        return (
            f"{cls.__module__}.{cls.__qualname__} is an AsyncToolset, which Earful does not "
            "model; stand in for its tools with FunctionTool + HttpRoute or Effect"
        )
    return None


def replace_toolset_tools(toolset: Any, new_tools: list[Any]) -> None:
    """Replace the inner tool list of a LiveKit ``Toolset`` for the duration of the run."""
    inner = toolset._tools
    if isinstance(inner, list):
        patches.replace_items(inner, new_tools)
    else:
        patches.setattr(toolset, "_tools", list(new_tools))


_BUILTIN_CANCELLABLE_TOOLS = frozenset({"lk_agents_cancel_task", "lk_agents_get_running_tasks"})


def is_builtin_cancellable_tool(tool: Any) -> bool:
    """Whether ``tool`` is one of LiveKit 1.9's auto-injected ``ToolFlag.CANCELLABLE`` tools."""
    info = getattr(tool, "info", None)
    return getattr(info, "name", None) in _BUILTIN_CANCELLABLE_TOOLS


@contextlib.contextmanager
def patch_builtin_cancellable_tools(witness_fn: Callable[[Any], Any]) -> Iterator[None]:
    """Witness LiveKit 1.9's auto-injected ``cancel_task`` / ``get_running_tasks`` tools."""
    try:
        from livekit.agents.voice import tool_executor
    except ImportError:
        yield
        return
    with contextlib.ExitStack() as stack:
        for attr in ("cancel_task", "get_running_tasks"):
            orig = getattr(tool_executor, attr, None)
            if orig is not None:
                stack.enter_context(patches.attribute(tool_executor, attr, witness_fn(orig)))
        yield


def tool_on_duplicate(tool: Any) -> str | None:
    """Return ``tool.info.on_duplicate`` when the installed release defines it."""
    info = getattr(tool, "info", None)
    val = getattr(info, "on_duplicate", None)
    return str(val) if val is not None else None


@contextlib.contextmanager
def guard_context_update(context: Any, refuse: Callable[..., Any]) -> Iterator[None]:
    """Intercept ``RunContext.update`` on releases that define it so Earful refuses by name."""
    if context is not None and hasattr(context, "update"):
        with patches.attribute(context, "update", refuse):
            yield
    else:
        yield


def is_witnessed(fn: Any) -> Any:
    return getattr(fn, _MARK, False)


def declared_effect(tool: Any) -> Any:
    return getattr(tool, _EFFECT, None)


def tool_name(fn: Any) -> Any:
    return getattr(fn, "__name__", type(fn).__name__)


def display_name(fn: Any) -> Any:
    return getattr(fn, "__name__", fn)


def function_call(context: Any) -> Any:
    return getattr(context, "function_call", None)


def called_name(call: Any) -> Any:
    return getattr(call, "name", None)


def call_id(call: Any) -> Any:
    return getattr(call, "call_id", None)


_MARK = "__earful_witnessed__"


_EFFECT = "__earful_effect__"


def mark_witnessed(wrapper: Callable[..., Any], effect: Any) -> None:
    setattr(wrapper, _MARK, True)
    setattr(wrapper, _EFFECT, effect)


def is_realtime_model(provider: object) -> bool:
    if isinstance(provider, lk_llm.RealtimeModel):
        return True
    duplex = getattr(lk_llm, "DuplexModel", None)
    if duplex is not None and isinstance(provider, duplex):
        return True
    if isinstance(provider, str):
        inf = getattr(lk, "inference", None)
        for checker in ("is_realtime_model", "is_duplex_model"):
            fn = getattr(inf, checker, None)
            if callable(fn) and fn(provider):
                return True
        low = provider.lower()
        return any(tok in low for tok in ("realtime", "-live", "gpt-live", "grok-voice"))
    return False


def realtime_capabilities(**kwargs: Any) -> lk_llm.RealtimeCapabilities:
    """Build ``RealtimeCapabilities`` keeping only fields supported by this release."""
    allowed = {f.name for f in dataclasses.fields(lk_llm.RealtimeCapabilities)}
    return lk_llm.RealtimeCapabilities(**{k: v for k, v in kwargs.items() if k in allowed})


def input_transcription_completed(
    *, item_id: str, transcript: str, is_final: bool
) -> lk_llm.InputTranscriptionCompleted:
    """Build ``InputTranscriptionCompleted`` safely across livekit-agents releases."""
    return lk_llm.InputTranscriptionCompleted(
        item_id=item_id, transcript=transcript, is_final=is_final
    )


def provider_model(provider: object) -> str | None:
    model = getattr(provider, "model", None)
    return model if isinstance(model, str) and model else None


def realtime_turn_detection(provider: object) -> Any:
    """Read any ``turn_detection`` setting carried on a LiveKit ``RealtimeModel``."""
    from livekit.agents.utils import is_given

    for holder in (provider, getattr(provider, "_opts", None)):
        if holder is None:
            continue
        td = getattr(holder, "turn_detection", None)
        if td is not None and is_given(td):
            return td
    return None


def request_room(request: Any, default: str) -> str:
    """Read ``request.room`` from a LiveKit room-API request, falling back to ``default``."""
    return str(getattr(request, "room", None) or default)


def request_identity(request: Any) -> Any:
    """Read ``request.identity`` from a LiveKit participant-removal request."""
    return getattr(request, "identity", None)


def delete_room_request(room: str) -> Any:
    from livekit import api

    return api.DeleteRoomRequest(room=room)


def sip_transfer_request(room: str, identity: str, transfer_to: str, play_dialtone: bool) -> Any:
    from livekit import api

    return api.TransferSIPParticipantRequest(
        room_name=room,
        participant_identity=identity,
        transfer_to=transfer_to,
        play_dialtone=play_dialtone,
    )


def sip_transfer_fields(request: Any) -> dict[str, Any]:
    """Read the room, participant, and destination fields from a LiveKit SIP transfer request."""
    return {
        "room": getattr(request, "room_name", ""),
        "participant": getattr(request, "participant_identity", ""),
        "transfer_to": getattr(request, "transfer_to", ""),
    }


def set_supplied_finalizer(sink: Any, finalizer: Callable[[int], Any]) -> None:
    """Attach a supplied-audio finalizer callback to ``sink`` if it supports one."""
    setter = getattr(sink, "set_supplied_finalizer", None)
    if callable(setter):
        setter(finalizer)


def make_synchronizer(
    next_in_chain_audio: Any,
    next_in_chain_text: Any,
    *,
    seconds_per_letter: float,
) -> lk_sync.TranscriptSynchronizer:
    """Build a ``TranscriptSynchronizer`` paced at Earful's ``seconds_per_letter`` letter rate."""
    letter_us = max(1, to_us(seconds_per_letter))
    rate = float(getattr(lk_sync, "STANDARD_SPEECH_RATE", 3.83))
    speed = (1_000_000.0 / letter_us) / rate

    def _hyphenate(word: str) -> list[str]:
        if not word.strip():
            return []
        return ["x"] * sum(is_alnum(ch) for ch in word)

    return lk_sync.TranscriptSynchronizer(
        next_in_chain_audio=next_in_chain_audio,
        next_in_chain_text=next_in_chain_text,
        speed=speed,
        hyphenate_word=_hyphenate,
    )


def _flat_tools(tools: Any) -> Iterator[Any]:
    for tool in tools or ():
        if is_toolset(tool):
            yield from _flat_tools(tool.tools)
        else:
            yield tool


def openai_tool_schemas(tools: Any) -> list[dict[str, Any]]:
    """Convert the tools the LiveKit request offers to Chat Completions functions."""
    schemas = []
    for tool in _flat_tools(tools):
        if isinstance(tool, lk_llm.FunctionTool):
            schemas.append(lk_llm.utils.build_legacy_openai_schema(tool))
        elif isinstance(tool, lk_llm.RawFunctionTool):
            raw = tool.info.raw_schema
            function = raw.get("function", raw)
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


def offered_tool_specs(tools: Any) -> dict[str, ToolSpec]:
    """Build normalized ``ToolSpec`` entries for the tools offered in a LiveKit LLM request."""
    specs: dict[str, ToolSpec] = {}
    for tool in _flat_tools(tools):
        if isinstance(tool, lk_llm.FunctionTool):
            schema = lk_llm.utils.build_legacy_openai_schema(tool, internally_tagged=True)
            taken = schema["parameters"]
            specs[tool.info.name] = ToolSpec(
                name=tool.info.name,
                properties=frozenset(taken.get("properties", {})),
                required=frozenset(taken.get("required", ())),
            )
        elif isinstance(tool, lk_llm.RawFunctionTool):
            specs[tool.info.name] = ToolSpec(name=tool.info.name, properties=None)
    return specs


def completion_usage(input_tokens: int, output_tokens: int) -> lk_llm.CompletionUsage:
    """Build ``CompletionUsage`` for a scripted LiveKit LLM response."""
    return lk_llm.CompletionUsage(
        completion_tokens=output_tokens,
        prompt_tokens=input_tokens,
        total_tokens=input_tokens + output_tokens,
    )
