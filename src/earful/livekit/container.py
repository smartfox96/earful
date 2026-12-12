"""In-memory LiveKit execution container: VirtualEnv, VirtualRoom, VirtualAPI, and
VirtualJobContext."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..core.witnessing import harness_error
from ..scripted.env import VIRTUAL_ENV_DEFAULTS, VirtualEnv
from ..scripted.kernel.ports import Ended
from . import seams
from .virtual_api import VirtualAPI


class NotModelled(CaseRefused, AttributeError):
    """A member of a LiveKit class that Earful's stand-in for it does not model."""


class _StandIn:
    """A stand-in for a LiveKit class. A public member it does not model is not there as it
    would be in a deployment: reading one makes the run invalid and names the member."""

    _models: ClassVar[str]

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        message = f"{self._models}.{name} is not modelled"
        harness_error(message)
        raise NotModelled(message)


@dataclass
class _VirtualTrackPublication:
    sid: str
    name: str = ""
    track: Any = None
    kind: int = 0
    source: int = 0
    muted: bool = False


@dataclass
class VirtualParticipant(_StandIn):
    """In-memory stand-in for a LiveKit local or remote participant."""

    _models = "RemoteParticipant"

    identity: str
    sid: str
    name: str = ""
    metadata: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    kind: int = 0
    track_publications: dict[str, Any] = field(default_factory=dict)
    _room: VirtualRoom | None = field(default=None, repr=False)
    _rpc_handlers: dict[str, Callable[..., Any]] = field(default_factory=dict, repr=False)

    async def publish_track(
        self, track: Any, publish_options: Any = None
    ) -> _VirtualTrackPublication:
        number = len(self.track_publications) + 1
        while f"TR_{number}" in self.track_publications:
            number += 1
        pub = _VirtualTrackPublication(f"TR_{number}", seams.track_name(track), track)
        self.track_publications[pub.sid] = pub
        return pub

    async def unpublish_track(self, track_sid: str) -> None:
        self.track_publications.pop(track_sid, None)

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

    def register_rpc_method(
        self, method_name: str, handler: Callable[..., Any] | None = None
    ) -> Any:
        def register(fn: Callable[..., Any]) -> Callable[..., Any]:
            self._rpc_handlers[method_name] = fn
            return fn

        return register(handler) if handler is not None else register

    async def invoke_rpc(
        self,
        method: str,
        payload: str = "",
        *,
        caller_identity: str = "caller",
        request_id: str = "rpc-1",
        response_timeout: float = 10.0,
    ) -> str:
        data = seams.rpc_invocation(method, payload, caller_identity, request_id, response_timeout)
        result = self._rpc_handlers[method](data)
        return await result if inspect.isawaitable(result) else result

    def unregister_rpc_method(self, method_name: str) -> None:
        self._rpc_handlers.pop(method_name, None)

    async def set_attributes(self, attributes: dict[str, str]) -> None:
        self.attributes.update(attributes)

    async def set_metadata(self, metadata: str) -> None:
        self.metadata = metadata

    async def set_name(self, name: str) -> None:
        self.name = name


@dataclass
class _VirtualLocalParticipant(VirtualParticipant):
    _models = "LocalParticipant"
    kind: int = field(default_factory=lambda: seams.participant_kind("agent"))
    _room: VirtualRoom | None = field(default=None, repr=False)

    async def publish_dtmf(self, *, code: int, digit: str) -> None:
        if self._room is not None:
            self._room.published_dtmf.append({"code": code, "digit": digit})


class VirtualRoom(_StandIn):
    """Deterministic in-memory LiveKit Room with event emitter, participants, and capture logs."""

    _models = "Room"

    def __init__(
        self,
        *,
        name: str = "earful-room",
        room_metadata: str = "",
        participant_identity: str = "caller",
        participant_metadata: str = "",
        participant_attributes: dict[str, str] | None = None,
        participant_kind: int | None = None,
        on_close: Callable[[str], None] | None = None,
        ledger: Ledger | None = None,
    ) -> None:
        self.name = name
        self.metadata = room_metadata
        self._sid = "RM_earful"
        self._connected = False
        self._on_close = on_close
        self._ledger = ledger
        self._handlers: dict[str, list[Callable[..., Any]]] = {}
        self.published_data: list[dict[str, Any]] = []
        self.published_dtmf: list[dict[str, Any]] = []
        self.rpc_calls: list[dict[str, Any]] = []
        self.local_participant: VirtualParticipant = _VirtualLocalParticipant(
            identity="agent", sid="PA_agent", name="agent", _room=self
        )
        attrs = dict(participant_attributes or {})
        resolved_kind = (
            participant_kind
            if participant_kind is not None
            else (
                seams.participant_kind("sip")
                if any(k.startswith("sip.") for k in attrs)
                else seams.participant_kind("standard")
            )
        )
        caller = VirtualParticipant(
            identity=participant_identity,
            sid="PA_caller",
            name=participant_identity,
            metadata=participant_metadata,
            attributes=attrs,
            kind=resolved_kind,
            _room=self,
        )
        self.remote_participants: dict[str, VirtualParticipant] = {caller.identity: caller}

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

    def disconnect_remote(self, identity: str | None = None) -> None:
        for key, participant in list(self.remote_participants.items()):
            if identity is None or participant.identity == identity:
                del self.remote_participants[key]
                self.emit("participant_disconnected", participant)

    async def disconnect(self, *, reason: Any = None) -> None:
        if not self._connected:
            return
        self._connected = False
        actual_reason = seams.client_initiated_reason() if reason is None else reason
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.room_disconnected", room=self.name)
        self.emit("disconnected", actual_reason)
        if self._on_close is not None:
            self._on_close("room_disconnected")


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
    attributes: dict[str, str] = field(default_factory=dict)
    state: _VirtualJobState = field(default_factory=_VirtualJobState)


@dataclass
class _VirtualJobInfo:
    fake_job: bool = True
    worker_id: str = "AW_earful"


@dataclass
class _VirtualProc:
    pid: int = 1
    executor_type: Any = field(default_factory=seams.default_executor_type)
    userdata: dict[str, Any] = field(default_factory=dict)
    http_proxy: str | None = None  # LiveKit's http_context reads it: a run uses no proxy


class _VirtualInferenceExecutor(_StandIn):
    """Stand-in for LiveKit's ``InferenceExecutor``. An application may hold it. A model run
    through it would take real time, so a call makes the run invalid and names the method."""

    _models = "InferenceExecutor"

    async def do_inference(self, method: str, data: bytes) -> bytes | None:
        message = f"InferenceExecutor.do_inference({method!r}) is not modelled"
        harness_error(message)
        raise NotModelled(message)


class VirtualJobContext(_StandIn):
    """Deterministic in-memory stand-in for ``livekit.agents.JobContext``."""

    _models = "JobContext"

    def __init__(
        self,
        *,
        room_name: str = "earful-room",
        room_metadata: str = "",
        job_metadata: str = "",
        participant_identity: str = "caller",
        participant_metadata: str = "",
        participant_attributes: dict[str, str] | None = None,
        participant_kind: int | None = None,
        ledger: Ledger | None = None,
        on_close: Callable[[str], None] | None = None,
    ) -> None:
        self._ledger = ledger
        self._on_close = on_close
        self.room = VirtualRoom(
            name=room_name,
            room_metadata=room_metadata,
            participant_identity=participant_identity,
            participant_metadata=participant_metadata,
            participant_attributes=participant_attributes,
            participant_kind=participant_kind,
            on_close=on_close,
            ledger=ledger,
        )
        self.job = _VirtualJob(
            metadata=job_metadata,
            room=type(
                "RoomInfo",
                (),
                {"name": room_name, "sid": "RM_earful", "metadata": room_metadata},
            )(),
        )
        self.proc = _VirtualProc()
        self.api = VirtualAPI(self.room, ledger, on_close)
        self.agent = self.room.local_participant
        self.log_context_fields: dict[str, Any] = {}
        self._primary_agent_session: Any = None
        self._redaction_enabled: bool = False
        self._session_host: Any = None
        self._telemetry_state: Any = None
        self._info = _VirtualJobInfo()
        self._tagger = seams.make_tagger()
        self._inference_executor = _VirtualInferenceExecutor()
        self._shutdown_callbacks: list[Callable[..., Any]] = []
        self._shutdown_reason: str = ""
        self._closed_future: asyncio.Future[Ended] | None = None

    @property
    def worker_id(self) -> str:
        return self._info.worker_id

    @property
    def primary_session(self) -> Any:
        return self._primary_agent_session

    def attach_session(self, session: Any) -> None:
        self._primary_agent_session = session

    @property
    def tagger(self) -> Any:
        return self._tagger

    @property
    def inference_executor(self) -> Any:
        return self._inference_executor

    def is_fake_job(self) -> bool:
        return True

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

    async def wait_for_participant(
        self, *, identity: str | None = None, kind: Any = None
    ) -> VirtualParticipant:
        self.room.set_connected(True)
        kinds = (
            None
            if kind is None
            else set(kind if isinstance(kind, (list, tuple, set, frozenset)) else [kind])
        )
        for participant in self.room.remote_participants.values():
            if (identity is None or participant.identity == identity) and (
                kinds is None or participant.kind in kinds
            ):
                return participant
        raise RuntimeError(f"no virtual participant with identity {identity!r} and kind {kind!r}")

    def transfer_sip_participant(
        self, participant: Any, transfer_to: str, play_dialtone: bool = False
    ) -> asyncio.Task[None]:
        identity = participant if isinstance(participant, str) else participant.identity
        request = seams.sip_transfer_request(self.room.name, identity, transfer_to, play_dialtone)
        return asyncio.ensure_future(self.api.sip.transfer_sip_participant(request))

    def add_shutdown_callback(self, callback: Callable[..., Any]) -> None:
        self._shutdown_callbacks.append(callback)

    def shutdown(self, reason: str = "") -> None:
        self._shutdown_reason = reason
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.job_shutdown", reason=reason)
        if self._on_close is not None:
            self._on_close(reason or "job_shutdown")

    def delete_room(self, room_name: str | None = None) -> asyncio.Task[None]:
        """As LiveKit's: the deletion runs whether or not the caller awaits it."""
        request = seams.delete_room_request(room_name or self.room.name)
        return asyncio.ensure_future(self.api.room.delete_room(request))

    async def run_shutdown_callbacks(
        self,
        reason: str | None = None,
        *,
        on_error: Callable[[BaseException, str], Any] | None = None,
    ) -> None:
        actual = self._shutdown_reason if reason is None else reason
        for cb in list(self._shutdown_callbacks):
            try:
                res = cb(actual) if _accepts_arg(cb) else cb()
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:
                if on_error is not None:
                    on_error(exc, "shutdown callback")
                else:
                    raise


def _accepts_arg(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
        for p in sig.parameters.values()
    )


@contextlib.contextmanager
def virtual_context(ctx: VirtualJobContext) -> Iterator[VirtualJobContext]:
    with seams.bind_job_context(ctx):
        yield ctx


__all__ = [
    "VIRTUAL_ENV_DEFAULTS",
    "VirtualAPI",
    "VirtualEnv",
    "VirtualJobContext",
    "VirtualParticipant",
    "VirtualRoom",
    "virtual_context",
]
