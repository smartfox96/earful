"""Access to framework internals used by the LiveKit adapter."""

from __future__ import annotations

import contextlib
import dataclasses
import typing
from collections.abc import Callable, Iterator
from typing import Any

import livekit.agents as lk
from livekit.agents import job as lk_job
from livekit.agents import llm as lk_llm
from livekit.agents import stt as lk_stt
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions
from livekit.agents.voice import agent_activity, io
from livekit.agents.voice.transcription.synchronizer import TranscriptSynchronizer

from ..scripted.parties.model import ToolSpec

__all__ = [
    "DEFAULT_API_CONNECT_OPTIONS",
    "NOT_GIVEN",
    "APIConnectOptions",
    "TranscriptSynchronizer",
    "io",
]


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


def agent_hook(agent: Any, name: str) -> Any:
    return getattr(agent, name, None)


_AGENT_WATCHED = "__earful_agent_watched__"


def is_agent_watched(agent: Any) -> bool:
    return bool(getattr(agent, _AGENT_WATCHED, False))


def mark_agent_watched(agent: Any) -> None:
    setattr(agent, _AGENT_WATCHED, True)


def vad_of(stream: Any) -> Any:
    return stream._vad


def recognizer_of(stream: Any) -> Any:
    return stream._stt


def model_of(stream: Any) -> Any:
    return stream._llm


def voice_of(stream: Any) -> Any:
    return stream._tts


def stream_input(stream: Any) -> Any:
    return stream._input_ch


def input_text(stream: Any) -> Any:
    return stream._input_text


def send_event(stream: Any, event: Any) -> None:
    stream._event_ch.send_nowait(event)


def mark_started(stream: Any) -> None:
    if "_mark_started" in dir(stream):
        stream._mark_started()


def close_reason(reason: Any) -> str:
    return str(getattr(reason, "value", reason))


def _private(agent: lk.Agent, name: str) -> Any:
    try:
        return getattr(agent, name)
    except AttributeError:
        raise ValueError(
            f"this livekit-agents release keeps Agent.{name} where Earful cannot read it, so "
            "the run's header could not state the agent's options"
        ) from None


def agent_option(agent: lk.Agent, option: str) -> Any:
    name = "_async_tool_options" if option == "tool_handling" else option
    return _private(agent, name)


def turn_handling(agent: lk.Agent) -> Any:
    return _private(agent, "_turn_handling")


def hints(fn: Callable[..., Any]) -> dict[str, Any]:
    try:
        return typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001 - unresolvable forward references
        return dict(getattr(fn, "__annotations__", {}))


def reply_required(shown: Any) -> Any:
    return getattr(shown, "reply_required", None)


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


@contextlib.contextmanager
def bind_job_context(ctx: Any) -> Iterator[None]:
    """Bind ``ctx`` into LiveKit's job ContextVar so ``get_job_context()`` returns it."""
    token = lk_job._JobContextVar.set(ctx)
    try:
        yield
    finally:
        lk_job._JobContextVar.reset(token)


@contextlib.contextmanager
def patch_agent_session(
    on_init: Callable[..., Any], on_start: Callable[..., Any]
) -> Iterator[tuple[Callable[..., Any], Callable[..., Any]]]:
    """Intercept ``AgentSession.__init__`` and ``AgentSession.start`` for the duration of a run."""
    orig_init = lk.AgentSession.__init__
    orig_start = lk.AgentSession.start

    def _init(self: Any, *args: Any, **kwargs: Any) -> None:
        on_init(self, orig_init, *args, **kwargs)

    async def _start(self: Any, *args: Any, **kwargs: Any) -> Any:
        return await on_start(self, orig_start, *args, **kwargs)

    lk.AgentSession.__init__ = _init  # type: ignore[method-assign]
    lk.AgentSession.start = _start  # type: ignore[method-assign]
    try:
        yield orig_init, orig_start
    finally:
        lk.AgentSession.__init__ = orig_init  # type: ignore[method-assign]
        lk.AgentSession.start = orig_start  # type: ignore[method-assign]


def watch_activity_updates(session: Any, on_agent: Callable[[lk.Agent], None]) -> None:
    """Invoke ``on_agent`` before every activity transition (handoffs and AgentTasks)."""
    orig = getattr(session, "_update_activity", None)
    if not callable(orig):
        return

    async def _wrapped(agent: lk.Agent, *args: Any, **kwargs: Any) -> Any:
        on_agent(agent)
        return await orig(agent, *args, **kwargs)

    session._update_activity = _wrapped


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


def request_room(request: Any, default: str) -> str:
    """Read ``request.room`` from a LiveKit room-API request, falling back to ``default``."""
    return str(getattr(request, "room", None) or default)


def request_identity(request: Any) -> Any:
    """Read ``request.identity`` from a LiveKit participant-removal request."""
    return getattr(request, "identity", None)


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


def wrap_session_update_options(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.update_options`` on a LiveKit session instance when present."""
    orig = getattr(session, "update_options", None)
    if callable(orig):
        setattr(session, "update_options", make_wrapper(orig))  # noqa: B010 - instance wrapper


def wrap_session_aclose(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.aclose`` on a LiveKit session instance when present."""
    orig = getattr(session, "aclose", None)
    if callable(orig):
        setattr(session, "aclose", make_wrapper(orig))  # noqa: B010 - instance wrapper


def wrap_session_update_agent(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.update_agent`` on a LiveKit session instance."""
    orig = getattr(session, "update_agent", None)
    if callable(orig):
        setattr(session, "update_agent", make_wrapper(orig))  # noqa: B010 - instance wrapper


def wrap_session_say(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.say`` on a LiveKit session instance when present."""
    orig = getattr(session, "say", None)
    if callable(orig):
        setattr(session, "say", make_wrapper(orig))  # noqa: B010 - instance wrapper


def wrap_session_events(
    session: Any,
    make_register: Callable[[Callable[..., Any]], Callable[..., Any]],
    make_off: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Wrap ``session.on``, ``session.once``, and ``session.off`` on a LiveKit session instance."""
    session.on = make_register(session.on)
    session.once = make_register(session.once)
    session.off = make_off(session.off)


def wrap_agent_update_tools(
    agent: lk.Agent, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``agent.update_tools`` once, marking the wrapper as witnessed."""
    if is_witnessed(agent.update_tools):
        return
    wrapped = make_wrapper(agent.update_tools)
    mark_witnessed(wrapped, None)
    setattr(agent, "update_tools", wrapped)  # noqa: B010 - instance wrapper


def set_agent_hook(agent: lk.Agent, hook_name: str, hook: Callable[..., Any]) -> None:
    """Bind a wrapped lifecycle or node hook onto a LiveKit ``Agent`` instance."""
    setattr(agent, hook_name, hook)


def clear_agent_provider(agent: lk.Agent, option: str) -> None:
    """Clear an agent-level provider override so the agent inherits the session's scripted one."""
    attr = f"_{option}"
    if hasattr(agent, attr):
        setattr(agent, attr, NOT_GIVEN)


def set_agent_turn_detector(agent: lk.Agent, detector: Any) -> None:
    """Replace an agent-level turn_detection override with Earful's scripted turn detector."""
    handling = getattr(agent, "_turn_handling", None)
    if isinstance(handling, dict) and "turn_detection" in handling:
        handling["turn_detection"] = detector


def normalize_option(value: Any) -> Any:
    """Convert LiveKit ``NOT_GIVEN`` sentinels to ``None``."""
    return None if value is NOT_GIVEN else value


def offered_tool_specs(tools: Any) -> dict[str, ToolSpec]:
    """Build normalized ``ToolSpec`` entries for the tools offered in a LiveKit LLM request."""
    specs: dict[str, ToolSpec] = {}
    for tool in tools or ():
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


def current_agent(session: Any) -> Any:
    """Return ``session.current_agent`` when active, or ``None``."""
    try:
        return getattr(session, "current_agent", None)
    except RuntimeError:
        return None
