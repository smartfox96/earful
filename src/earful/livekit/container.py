"""In-memory LiveKit execution container: VirtualEnv, VirtualRoom, VirtualJobContext,
ScriptedTurnDetector, and single-seam AgentSession/Agent provider interception."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import livekit.agents as lk
from livekit.agents.utils import is_given

from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..scripted.env import VIRTUAL_ENV_DEFAULTS, VirtualEnv
from ..scripted.kernel.ports import Ended
from . import seams


class ScriptedTurnDetector:
    """Deterministic end-of-turn detector satisfying ``livekit.agents.voice.turn._TurnDetector``."""

    def __init__(
        self,
        probability: float = 1.0,
        threshold: float = 0.5,
        *,
        ledger: Ledger | None = None,
        early_eou: dict[int, int] | None = None,
        late_eou: dict[int, int] | None = None,
    ) -> None:
        self._probability, self._threshold, self._ledger = probability, threshold, ledger
        self._early, self._late, self._calls = dict(early_eou or {}), dict(late_eou or {}), 0

    @property
    def model(self) -> str:
        return "earful-scripted"

    @property
    def provider(self) -> str:
        return "earful"

    async def unlikely_threshold(self, language: Any = None) -> float | None:
        return self._threshold

    async def supports_language(self, language: Any = None) -> bool:
        return True

    async def predict_end_of_turn(self, chat_ctx: Any, *, timeout: float | None = None) -> float:
        self._calls += 1
        if self._calls in self._early:
            us = self._early[self._calls]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.early_eou", nth=self._calls, us=us
                )
            return 1.0
        if self._calls in self._late:
            us = self._late[self._calls]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.late_eou", nth=self._calls, us=us
                )
            if us > 0:
                await asyncio.sleep(min(us / 1_000_000, (timeout or 10.0) * 0.5))
            return 0.0
        return self._probability


@dataclass
class VirtualParticipant:
    """In-memory stand-in for a LiveKit local or remote participant."""

    identity: str
    sid: str
    name: str = ""
    metadata: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    kind: int = 0
    track_publications: dict[str, Any] = field(default_factory=dict)
    _room: VirtualRoom | None = field(default=None, repr=False)
    _rpc_handlers: dict[str, Callable[..., Any]] = field(default_factory=dict, repr=False)

    async def publish_data(
        self,
        payload: bytes | str,
        *,
        reliable: bool = True,
        destination_identities: list[str] | None = None,
        topic: str = "",
    ) -> None:
        if self._room is not None:
            self._room.published_data.append(
                {
                    "payload": payload,
                    "reliable": reliable,
                    "destination_identities": list(destination_identities or ()),
                    "topic": topic,
                }
            )

    async def perform_rpc(
        self,
        *,
        destination_identity: str,
        method: str,
        payload: str = "",
        response_timeout: float | None = None,
    ) -> str:
        if self._room is not None:
            self._room.rpc_calls.append(
                {
                    "destination_identity": destination_identity,
                    "method": method,
                    "payload": payload,
                }
            )
        return ""

    def register_rpc_method(self, method_name: str, handler: Callable[..., Any]) -> None:
        self._rpc_handlers[method_name] = handler

    def unregister_rpc_method(self, method_name: str) -> None:
        self._rpc_handlers.pop(method_name, None)

    async def set_attributes(self, attributes: dict[str, str]) -> None:
        self.attributes.update(attributes)

    async def set_metadata(self, metadata: str) -> None:
        self.metadata = metadata

    async def set_name(self, name: str) -> None:
        self.name = name


class VirtualRoom:
    """Deterministic in-memory LiveKit Room with event emitter, participants, and capture logs."""

    def __init__(
        self,
        *,
        name: str = "earful-room",
        participant_identity: str = "caller",
        participant_attributes: dict[str, str] | None = None,
        on_close: Callable[[str], None] | None = None,
        ledger: Ledger | None = None,
    ) -> None:
        self.name = name
        self.metadata = ""
        self._sid = "RM_earful"
        self._connected = False
        self._on_close = on_close
        self._ledger = ledger
        self._handlers: dict[str, list[Callable[..., Any]]] = {}
        self.published_data: list[dict[str, Any]] = []
        self.rpc_calls: list[dict[str, Any]] = []
        self.local_participant = VirtualParticipant(
            identity="agent", sid="PA_agent", name="agent", _room=self
        )
        caller = VirtualParticipant(
            identity=participant_identity,
            sid="PA_caller",
            name=participant_identity,
            attributes=dict(participant_attributes or {}),
            _room=self,
        )
        self.remote_participants: dict[str, VirtualParticipant] = {caller.sid: caller}

    @property
    def connection_state(self) -> int:
        return 1 if self._connected else 0

    def set_connected(self, value: bool) -> None:
        self._connected = value

    def isconnected(self) -> bool:
        return self._connected

    async def sid(self) -> str:
        return self._sid

    def on(self, event: str, callback: Callable[..., Any] | None = None) -> Any:
        if callback is None:

            def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                self._handlers.setdefault(event, []).append(fn)
                return fn

            return decorator
        self._handlers.setdefault(event, []).append(callback)
        return callback

    def once(self, event: str, callback: Callable[..., Any] | None = None) -> Any:
        def _register(fn: Callable[..., Any]) -> Callable[..., Any]:
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                self.off(event, wrapper)
                return fn(*args, **kwargs)

            self._handlers.setdefault(event, []).append(wrapper)
            return fn

        return _register if callback is None else _register(callback)

    def off(self, event: str, callback: Callable[..., Any]) -> None:
        handlers = self._handlers.get(event)
        if handlers and callback in handlers:
            handlers.remove(callback)

    def emit(self, event: str, *args: Any) -> None:
        for fn in list(self._handlers.get(event, ())):
            fn(*args)

    async def disconnect(self) -> None:
        if not self._connected:
            return
        self._connected = False
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.room_disconnected", room=self.name)
        self.emit("disconnected", "CLIENT_INITIATED")
        if self._on_close is not None:
            self._on_close("room_disconnected")


class _VirtualRoomService:
    def __init__(
        self, room: VirtualRoom, ledger: Ledger | None, on_close: Callable[[str], None] | None
    ) -> None:
        self._room = room
        self._ledger = ledger
        self._on_close = on_close
        self.deleted_rooms: list[str] = []

    async def delete_room(self, request: Any = None) -> Any:
        name = seams.field(request, "room", None) or self._room.name
        self.deleted_rooms.append(str(name))
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.room_deleted", room=str(name))
        self._room.set_connected(False)
        if self._on_close is not None:
            self._on_close("room_deleted")
        return None

    async def list_participants(self, request: Any = None) -> Any:
        return type(
            "ListParticipantsResponse",
            (),
            {"participants": list(self._room.remote_participants.values())},
        )()

    async def remove_participant(self, request: Any = None) -> None:
        identity = seams.field(request, "identity", None)
        for sid, p in list(self._room.remote_participants.items()):
            if p.identity == identity:
                del self._room.remote_participants[sid]

    async def update_participant(self, request: Any = None) -> Any:
        return None


class _VirtualSIPService:
    def __init__(self, ledger: Ledger | None) -> None:
        self._ledger = ledger
        self.transfers: list[dict[str, Any]] = []

    async def transfer_sip_participant(self, request: Any = None) -> None:
        info = {
            "room": seams.field(request, "room_name", ""),
            "participant": seams.field(request, "participant_identity", ""),
            "transfer_to": seams.field(request, "transfer_to", ""),
        }
        self.transfers.append(info)
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.sip_transferred", **info)

    async def create_sip_participant(self, request: Any = None) -> Any:
        return None


class VirtualAPI:
    """In-memory LiveKitAPI stub exposing ``room`` and ``sip`` services."""

    def __init__(
        self, room: VirtualRoom, ledger: Ledger | None, on_close: Callable[[str], None] | None
    ) -> None:
        self.room = _VirtualRoomService(room, ledger, on_close)
        self.sip = _VirtualSIPService(ledger)

    async def aclose(self) -> None:
        pass


@dataclass
class _VirtualJobState:
    agent_id: str = "AG_earful"


@dataclass
class _VirtualJob:
    id: str = "AJ_earful"
    metadata: str = ""
    room: Any = None
    enable_recording: bool = False
    enable_redaction: bool = False
    agent_name: str = ""
    dispatch_id: str = ""
    state: _VirtualJobState = field(default_factory=_VirtualJobState)


@dataclass
class _VirtualJobInfo:
    worker_id: str = "AW_earful"


@dataclass
class _VirtualProc:
    userdata: dict[str, Any] = field(default_factory=dict)


class VirtualJobContext:
    """Deterministic in-memory stand-in for ``livekit.agents.JobContext``."""

    def __init__(
        self,
        *,
        room_name: str = "earful-room",
        job_metadata: str = "",
        participant_identity: str = "caller",
        participant_attributes: dict[str, str] | None = None,
        ledger: Ledger | None = None,
        on_close: Callable[[str], None] | None = None,
    ) -> None:
        self._ledger = ledger
        self._on_close = on_close
        self.room = VirtualRoom(
            name=room_name,
            participant_identity=participant_identity,
            participant_attributes=participant_attributes,
            on_close=on_close,
            ledger=ledger,
        )
        self.job = _VirtualJob(
            metadata=job_metadata,
            room=type("RoomInfo", (), {"name": room_name, "sid": "RM_earful", "metadata": ""})(),
        )
        self.proc = _VirtualProc()
        self.api = VirtualAPI(self.room, ledger, on_close)
        self.agent = self.room.local_participant
        self.is_fake_job = True
        self.log_context_fields: dict[str, Any] = {}
        self._primary_agent_session: Any = None
        self._redaction_enabled: bool = False
        self._session_host: Any = None
        self._telemetry_state: Any = None
        self._info = _VirtualJobInfo()
        self._shutdown_callbacks: list[Callable[..., Any]] = []
        self._closed_future: asyncio.Future[Ended] | None = None

    def init_recording(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def _init_recording(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def simulation_context(self) -> None:
        return None

    @property
    def local_participant_identity(self) -> str:
        return self.room.local_participant.identity

    async def connect(self, *_args: Any, **_kwargs: Any) -> None:
        self.room.set_connected(True)

    async def wait_for_participant(self, *, identity: str | None = None) -> VirtualParticipant:
        for participant in self.room.remote_participants.values():
            if identity is None or participant.identity == identity:
                return participant
        raise RuntimeError(f"no virtual participant with identity {identity!r}")

    def add_shutdown_callback(self, callback: Callable[..., Any]) -> None:
        self._shutdown_callbacks.append(callback)

    def shutdown(self, reason: str = "") -> None:
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.job_shutdown", reason=reason)
        if self._on_close is not None:
            self._on_close(reason or "job_shutdown")

    async def delete_room(self) -> None:
        await self.api.room.delete_room()

    async def run_shutdown_callbacks(self, reason: str = "") -> None:
        for cb in list(self._shutdown_callbacks):
            res = cb(reason) if _accepts_arg(cb) else cb()
            if asyncio.iscoroutine(res):
                await res


def _accepts_arg(fn: Callable[..., Any]) -> bool:
    import inspect

    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
        for p in sig.parameters.values()
    )


def describe_provider(value: Any) -> str:
    """Exact runtime class (and model identifier if available) of a substituted provider."""
    if isinstance(value, str):
        return value
    cls = type(value)
    name = f"{cls.__module__}.{cls.__qualname__}"
    model = seams.provider_model(value)
    return f"{name}({model})" if model else name


def check_not_realtime(provider: Any, where: str) -> None:
    """Refuse RealtimeModel instances or realtime model strings by exact runtime class."""
    if seams.is_realtime_model(provider):
        cls = type(provider)
        raise CaseRefused(
            f"{where}: {cls.__module__}.{cls.__qualname__} is a speech-to-speech model. "
            "Earful runs a separate recognizer, model and voice."
        )
    if isinstance(provider, str) and "realtime" in provider.lower():
        raise CaseRefused(
            f"{where}: {provider!r} is a speech-to-speech model. "
            "Earful runs a separate recognizer, model and voice."
        )


def substitute_agent_providers(
    agent: lk.Agent,
    substituted: dict[str, str],
    turn_detector: ScriptedTurnDetector,
    *,
    allow_realtime: bool = True,
) -> bool:
    """Inspect and substitute any provider or turn-detector overrides set directly on ``agent``.
    Returns True if the agent declared a realtime speech-to-speech model."""
    label = type(agent).__name__
    saw_realtime = False
    for option in ("stt", "vad", "llm", "tts"):
        try:
            value = seams.agent_option(agent, option)
        except ValueError:
            continue
        if not is_given(value) or value is None:
            continue
        if option == "llm" and seams.is_realtime_model(value):
            if not allow_realtime:
                check_not_realtime(value, f"{label}.llm")
            saw_realtime = True
            substituted[f"{label}.realtime_model"] = describe_provider(value)
        else:
            substituted[f"{label}.{option}"] = describe_provider(value)
        seams.clear_agent_provider(agent, option)
    handling = seams.turn_handling(agent)
    td = handling.get("turn_detection") if isinstance(handling, dict) else None
    if is_given(td) and td not in (None, "vad") and not isinstance(td, ScriptedTurnDetector):
        substituted[f"{label}.turn_detection"] = describe_provider(td)
        seams.set_agent_turn_detector(agent, turn_detector)
    return saw_realtime


@contextlib.contextmanager
def virtual_context(ctx: VirtualJobContext) -> Iterator[VirtualJobContext]:
    with seams.bind_job_context(ctx):
        yield ctx


__all__ = [
    "VIRTUAL_ENV_DEFAULTS",
    "ScriptedTurnDetector",
    "VirtualAPI",
    "VirtualEnv",
    "VirtualJobContext",
    "VirtualParticipant",
    "VirtualRoom",
    "check_not_realtime",
    "describe_provider",
    "substitute_agent_providers",
    "virtual_context",
]
