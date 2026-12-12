"""LiveKit agent and session hooks, options, and lifecycle seams."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import inspect
from collections.abc import AsyncIterator, Callable, Generator, Iterator
from typing import Any

import livekit.agents as lk
from livekit import rtc
from livekit.agents import job as lk_job
from livekit.agents.types import NOT_GIVEN
from livekit.agents.utils import http_context

from ...scripted import patches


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
    for name, value in (("_vad", None), ("_stt", None), ("_llm", rt_model), ("_tts", None)):
        patches.setattr(session, name, value)
    handling = session._opts.turn_handling
    patches.setitem(handling, "turn_detection", "realtime_llm")
    patches.setitem(handling, "interruption", interruption)
    if hasattr(session, "_turn_detection"):
        patches.setattr(session, "_turn_detection", "realtime_llm")


def agent_hook(agent: Any, name: str) -> Any:
    return getattr(agent, name, None)


_AGENT_WATCHED = "__earful_agent_watched__"


def is_agent_watched(agent: Any) -> bool:
    return bool(getattr(agent, _AGENT_WATCHED, False))


def mark_agent_watched(agent: Any) -> None:
    patches.setattr(agent, _AGENT_WATCHED, True)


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


@contextlib.asynccontextmanager
async def bind_http_context() -> AsyncIterator[None]:
    """LiveKit's shared aiohttp session for the run, opened and closed as a job process does."""
    http_context._new_session_ctx()
    try:
        yield
    finally:
        await http_context._close_http_ctx()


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

    with (
        patches.attribute(lk.AgentSession, "__init__", _init),
        patches.attribute(lk.AgentSession, "start", _start),
    ):
        yield orig_init, orig_start


def watch_activity_updates(session: Any, on_agent: Callable[[lk.Agent], None]) -> None:
    """Invoke ``on_agent`` before every activity transition (handoffs and AgentTasks)."""
    orig = getattr(session, "_update_activity", None)
    if not callable(orig):
        return

    async def _wrapped(agent: lk.Agent, *args: Any, **kwargs: Any) -> Any:
        on_agent(agent)
        return await orig(agent, *args, **kwargs)

    patches.setattr(session, "_update_activity", _wrapped)


def wrap_session_update_options(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.update_options`` on a LiveKit session instance when present."""
    if callable(getattr(session, "update_options", None)):
        patches.wrap(session, "update_options", make_wrapper)


def wrap_session_aclose(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.aclose`` on a LiveKit session instance when present."""
    if callable(getattr(session, "aclose", None)):
        patches.wrap(session, "aclose", make_wrapper)


def wrap_session_update_agent(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.update_agent`` on a LiveKit session instance."""
    if callable(getattr(session, "update_agent", None)):
        patches.wrap(session, "update_agent", make_wrapper)


def wrap_session_say(
    session: Any, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``session.say`` on a LiveKit session instance when present."""
    if callable(getattr(session, "say", None)):
        patches.wrap(session, "say", make_wrapper)


def wrap_session_events(
    session: Any,
    make_register: Callable[[Callable[..., Any]], Callable[..., Any]],
    make_off: Callable[[Callable[..., Any]], Callable[..., Any]],
) -> None:
    """Wrap ``session.on``, ``session.once``, and ``session.off`` on a LiveKit session instance."""
    patches.wrap(session, "on", make_register)
    patches.wrap(session, "once", make_register)
    patches.wrap(session, "off", make_off)


def wrap_agent_update_tools(
    agent: lk.Agent, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``agent.update_tools`` once, marking the wrapper as witnessed."""
    # Resolve through the seam facade so instrumentation can replace either operation.
    from .. import seams

    if seams.is_witnessed(agent.update_tools):
        return

    def witnessed(update_tools: Callable[..., Any]) -> Callable[..., Any]:
        wrapped = make_wrapper(update_tools)
        seams.mark_witnessed(wrapped, None)
        return wrapped

    patches.wrap(agent, "update_tools", witnessed)


def set_agent_hook(agent: lk.Agent, hook_name: str, hook: Callable[..., Any]) -> None:
    """Bind a wrapped lifecycle or node hook onto a LiveKit ``Agent`` instance for the run."""
    patches.setattr(agent, hook_name, hook)


def clear_agent_provider(agent: lk.Agent, option: str) -> None:
    """Clear an agent-level provider override so the agent inherits the session's scripted one."""
    attr = f"_{option}"
    if hasattr(agent, attr):
        patches.setattr(agent, attr, NOT_GIVEN)


def set_agent_turn_detector(agent: lk.Agent, detector: Any) -> None:
    """Replace an agent-level turn_detection override with Earful's scripted turn detector."""
    handling = getattr(agent, "_turn_handling", None)
    if isinstance(handling, dict) and "turn_detection" in handling:
        patches.setitem(handling, "turn_detection", detector)


def normalize_option(value: Any) -> Any:
    """Convert LiveKit ``NOT_GIVEN`` sentinels to ``None``."""
    return None if value is NOT_GIVEN else value


def current_agent(session: Any) -> Any:
    """Return ``session.current_agent`` when active, or ``None``."""
    try:
        return getattr(session, "current_agent", None)
    except RuntimeError:
        return None


def client_initiated_reason() -> Any:
    """Return ``rtc.DisconnectReason.CLIENT_INITIATED``."""
    return rtc.DisconnectReason.CLIENT_INITIATED


def participant_kind(name: str) -> int:
    """Return the integer ``rtc.ParticipantKind`` value for ``name`` (standard/sip/agent)."""
    return int(rtc.ParticipantKind.Value(f"PARTICIPANT_KIND_{name.upper()}"))


class _FallbackTagger:
    def __init__(self) -> None:
        self._tags: dict[str, dict[str, Any] | None] = {}
        self._outcome_reason: str | None = None

    def success(self, reason: str | None = None) -> None:
        self._tags.pop("lk.fail", None)
        self._tags["lk.success"] = None
        self._outcome_reason = reason

    def fail(self, reason: str | None = None) -> None:
        self._tags.pop("lk.success", None)
        self._tags["lk.fail"] = None
        self._outcome_reason = reason

    def add(self, tag: str, *, metadata: dict[str, Any] | None = None) -> None:
        self._tags[tag] = metadata

    def remove(self, tag: str) -> None:
        self._tags.pop(tag, None)

    @property
    def tags(self) -> set[str]:
        return set(self._tags)

    @property
    def outcome(self) -> str | None:
        if "lk.success" in self._tags:
            return "success"
        if "lk.fail" in self._tags:
            return "fail"
        return None

    @property
    def outcome_reason(self) -> str | None:
        return self._outcome_reason


def make_tagger() -> Any:
    """Return a LiveKit ``Tagger`` on 1.9+ releases, or a compatible fallback on earlier ones."""
    tagger_cls = getattr(lk_job, "Tagger", None)
    return tagger_cls() if callable(tagger_cls) else _FallbackTagger()


def is_server_or_options(target: Any) -> bool:
    """Whether ``target`` is a LiveKit ``AgentServer``, ``WorkerOptions``, or ``ServerOptions``."""
    classes = tuple(
        cls
        for name in ("AgentServer", "WorkerOptions", "ServerOptions")
        if isinstance((cls := getattr(lk, name, None)), type)
    )
    return bool(classes) and isinstance(target, classes)


def _is_default_prewarm(fn: Any) -> bool:
    return fn is None or getattr(fn, "__name__", "") == "_default_setup_fnc"


def unwrap_entrypoint_target(target: Any) -> tuple[Callable[..., Any], Callable[..., Any] | None]:
    """Extract ``(entrypoint_fnc, prewarm_fnc)`` from ``AgentServer`` / ``WorkerOptions``."""
    server_cls = getattr(lk, "AgentServer", None)
    if isinstance(server_cls, type) and isinstance(target, server_cls):
        entry = getattr(target, "_entrypoint_fnc", None)
        if entry is None:
            raise ValueError("AgentServer has no registered @server.rtc_session() entrypoint")
        if not callable(entry):
            raise TypeError("AgentServer._entrypoint_fnc is not callable")
        setup = getattr(target, "_setup_fnc", None)
        return entry, (None if _is_default_prewarm(setup) else setup)
    entry = getattr(target, "entrypoint_fnc", None)
    if entry is None:
        raise ValueError(f"{type(target).__name__} has no entrypoint_fnc")
    if not callable(entry):
        raise TypeError(f"{type(target).__name__}.entrypoint_fnc is not callable")
    prewarm = getattr(target, "prewarm_fnc", None)
    return entry, (None if _is_default_prewarm(prewarm) else prewarm)


def find_module_prewarm(entry_fn: Any) -> Callable[..., Any] | None:
    """Find a module-level ``AgentServer._setup_fnc`` or ``WorkerOptions.prewarm_fnc``
    registered alongside ``entry_fn``."""
    globs = getattr(entry_fn, "__globals__", None)
    if not isinstance(globs, dict):
        return None
    for value in globs.values():
        if not is_server_or_options(value):
            continue
        try:
            found_entry, prewarm = unwrap_entrypoint_target(value)
        except ValueError:
            continue
        if found_entry is entry_fn and prewarm is not None:
            return prewarm
    return None


class _StubPlayHandle:
    def done(self) -> bool:
        return True

    def stop(self) -> None:
        pass

    async def wait_for_playout(self) -> None:
        return None

    def __await__(self) -> Generator[Any, None, _StubPlayHandle]:
        async def _done() -> _StubPlayHandle:
            return self

        return _done().__await__()


@contextlib.contextmanager
def patch_background_audio() -> Iterator[None]:
    """Patch ``BackgroundAudioPlayer`` to deterministic in-memory no-ops during a run."""
    bap_cls = getattr(lk, "BackgroundAudioPlayer", None)
    if bap_cls is None:
        yield
        return
    try:
        from livekit.agents.voice.background_audio import PlayHandle
    except ImportError:
        PlayHandle = None  # type: ignore[assignment,misc]

    class _BackgroundAudioPatch:
        def __init__(
            self,
            *,
            ambient_sound: Any = NOT_GIVEN,
            thinking_sound: Any = NOT_GIVEN,
            stream_timeout_ms: int = 200,
        ) -> None:
            _ = stream_timeout_ms
            self._ambient_sound = ambient_sound if ambient_sound is not NOT_GIVEN else None
            self._thinking_sound = thinking_sound if thinking_sound is not NOT_GIVEN else None
            self.publication = None
            self._play_tasks: list[Any] = []
            self._ambient_handle = None
            self._thinking_handle = None

        async def start(self, *_args: Any, **_kwargs: Any) -> None:
            _ = self

        def play(self, *_args: Any, **_kwargs: Any) -> Any:
            _ = self
            if PlayHandle is not None:
                try:
                    asyncio.get_running_loop()
                    handle = PlayHandle()
                    handle._mark_playout_done()
                    return handle
                except RuntimeError:
                    pass
            return _StubPlayHandle()

        async def aclose(self) -> None:
            _ = self

    with (
        patches.attribute(bap_cls, "__init__", _BackgroundAudioPatch.__init__),
        patches.attribute(bap_cls, "start", _BackgroundAudioPatch.start),
        patches.attribute(bap_cls, "play", _BackgroundAudioPatch.play),
        patches.attribute(bap_cls, "aclose", _BackgroundAudioPatch.aclose),
    ):
        yield


class _StubSileroVAD:
    model = "silero-stub"
    provider = "earful"


@contextlib.contextmanager
def stub_silero_vad() -> Iterator[None]:
    """Stub ``livekit.plugins.silero.VAD.load`` when installed so prewarm spawns no ONNX threads."""
    try:
        silero: Any = importlib.import_module("livekit.plugins.silero")
    except ImportError:
        silero = None
    vad_cls = getattr(silero, "VAD", None)
    if vad_cls is None or not hasattr(vad_cls, "load"):
        yield
        return

    def _load(cls: Any, *_args: Any, **_kwargs: Any) -> Any:
        _ = cls
        return _StubSileroVAD()

    with patches.attribute(vad_cls, "load", classmethod(_load)):
        yield


@contextlib.contextmanager
def skip_turn_detector_languages() -> Iterator[None]:
    """Build ``livekit.plugins.turn_detector`` models without reading their downloaded
    ``languages.json`` when the plugin is installed: the scripted turn detector replaces them."""
    try:
        plugin: Any = importlib.import_module("livekit.plugins.turn_detector.base")
    except ImportError:
        plugin = None
    model_cls = getattr(plugin, "EOUModelBase", None)
    init = model_cls.__init__ if model_cls is not None else None
    if init is None or "load_languages" not in inspect.signature(init).parameters:
        yield
        return

    def _init(self: Any, *args: Any, **kwargs: Any) -> None:
        init(self, *args, **{**kwargs, "load_languages": False})

    with patches.attribute(model_cls, "__init__", _init):
        yield


def wrap_agent_update_options(
    agent: lk.Agent, make_wrapper: Callable[[Callable[..., Any]], Callable[..., Any]]
) -> None:
    """Wrap ``agent.update_options`` on 1.8+/1.9+ LiveKit agents when present."""
    if callable(getattr(agent, "update_options", None)):
        patches.wrap(agent, "update_options", make_wrapper)
