"""LiveKit agent and session hooks, options, and lifecycle seams."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from typing import Any

import livekit.agents as lk
from livekit import rtc
from livekit.agents import job as lk_job
from livekit.agents.types import NOT_GIVEN


def default_executor_type() -> Any:
    return lk.JobExecutorType.PROCESS


def track_name(track: Any) -> str:
    return getattr(track, "name", "") or getattr(track, "sid", "")


def rpc_invocation(
    method: str, payload: str, caller_identity: str, request_id: str, response_timeout: float
) -> rtc.RpcInvocationData:
    data = rtc.RpcInvocationData(
        request_id=request_id,
        caller_identity=caller_identity,
        payload=payload,
        response_timeout=response_timeout,
    )
    if hasattr(data, "method"):
        data.method = method
    return data


def upgrade_session_to_realtime(session: Any, rt_model: Any, interruption: Any) -> None:
    session._vad = None
    session._stt = None
    session._llm = rt_model
    session._tts = None
    session._opts.turn_handling["turn_detection"] = "realtime_llm"
    session._opts.turn_handling["interruption"] = interruption
    if hasattr(session, "_turn_detection"):
        session._turn_detection = "realtime_llm"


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
    # Resolve through the seam facade so instrumentation can replace either operation.
    from .. import seams

    if seams.is_witnessed(agent.update_tools):
        return
    wrapped = make_wrapper(agent.update_tools)
    seams.mark_witnessed(wrapped, None)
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


def current_agent(session: Any) -> Any:
    """Return ``session.current_agent`` when active, or ``None``."""
    try:
        return getattr(session, "current_agent", None)
    except RuntimeError:
        return None
