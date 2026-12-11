"""In-memory Pipecat transport, client, runner-arguments, and turn-analyzer stand-ins."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from pipecat.audio.turn.base_turn_analyzer import (
    BaseTurnAnalyzer,
    BaseTurnParams,
    EndOfTurnState,
)
from pipecat.frames.frames import Frame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.transports.base_transport import BaseTransport

from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..core.timebase import to_seconds
from . import seams
from .providers import ScriptedUser
from .sink import ClockedOutput

_TRANSPORT_SPECIFIC_ATTRS = frozenset(
    {"room_url", "token", "webrtc_connection", "websocket", "call_data"}
)


class VirtualClient(dict[str, Any]):
    """Client/participant payload supporting both dict-key and attribute access."""

    def __init__(self, client_id: str, session_id: str) -> None:
        super().__init__(
            id=client_id,
            client_id=client_id,
            pc_id=client_id,
            session_id=session_id,
            user_name="caller",
            info={"userName": "caller", "sessionId": session_id},
        )

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


@dataclass
class FakeRunnerArguments(RunnerArguments):
    """Virtual ``RunnerArguments`` passed to unmodified ``bot(runner_args)`` or
    ``run_bot(transport, runner_args)`` entrypoints."""

    transport_type: str = field(default="virtual", kw_only=True)

    def __getattr__(self, name: str) -> Any:
        if name in _TRANSPORT_SPECIFIC_ATTRS:
            raise CaseRefused(
                f"runner_args.{name} is transport-specific and unavailable in virtual runs; "
                "build your transport with `await create_transport(runner_args, transport_params)` "
                "so Earful can substitute VirtualTransport"
            )
        raise AttributeError(name)


class VirtualTransport(BaseTransport):
    """In-memory ``BaseTransport`` backed by Earful's ``ScriptedUser`` and ``ClockedOutput``."""

    _EVENTS = (
        "on_client_connected",
        "on_client_disconnected",
        "on_app_message",
        "on_first_participant_joined",
        "on_participant_joined",
        "on_participant_left",
        "on_client_ready",
        "on_joined",
        "on_left",
        "on_session_timeout",
    )

    def __init__(
        self,
        user: ScriptedUser,
        output: ClockedOutput,
        *,
        session_id: str = "earful-session",
        client_id: str = "virtual-client",
    ) -> None:
        super().__init__(name="EarfulVirtualTransport")
        self._user = user
        self._output = output
        self._client = VirtualClient(client_id, session_id)
        for name in self._EVENTS:
            seams.register_transport_event(self, name, sync=True)

    def input(self) -> FrameProcessor:
        return self._user

    def output(self) -> FrameProcessor:
        return self._output

    def get_client_id(self, client: Any) -> str:
        return seams.client_id(client, self._client["id"])

    async def capture_participant_transcription(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    async def capture_participant_audio(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    async def fire_connected(self) -> None:
        await seams.call_event(self, "on_client_connected", self._client)
        await seams.call_event(self, "on_first_participant_joined", self._client)
        await seams.call_event(self, "on_participant_joined", self._client)
        await seams.call_event_adaptive(self, "on_client_ready", self._client)

    async def fire_disconnected(self) -> None:
        await seams.call_event(self, "on_client_disconnected", self._client)
        await seams.call_event(self, "on_participant_left", self._client, "left")

    async def fire_app_message(self, message: Any) -> None:
        await seams.call_event(self, "on_app_message", message, self._client)


class ScriptedTurnAnalyzer(BaseTurnAnalyzer):
    """Deterministic zero-thread ``BaseTurnAnalyzer`` for virtualized turn stop strategies."""

    def __init__(
        self,
        *,
        sample_rate: int | None = None,
        ledger: Ledger | None = None,
        late_eou: dict[int, int] | None = None,
    ) -> None:
        super().__init__(sample_rate=sample_rate)
        self._turn_params = BaseTurnParams()
        self._triggered = False
        self._ledger = ledger
        self._late = dict(late_eou or {})
        self._turns = 0

    @property
    def speech_triggered(self) -> bool:
        return self._triggered

    @property
    def params(self) -> BaseTurnParams:
        return self._turn_params

    def append_audio(self, buffer: bytes, is_speech: bool) -> EndOfTurnState:
        if is_speech:
            self._triggered = True
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, Any]:
        self._turns += 1
        if self._turns in self._late:
            us = self._late[self._turns]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.late_eou", nth=self._turns, us=us
                )
            if us > 0:
                await asyncio.sleep(to_seconds(us))
            return EndOfTurnState.COMPLETE, None
        return EndOfTurnState.COMPLETE, None

    def clear(self) -> None:
        self._triggered = False


class _PassThrough(FrameProcessor):
    """Replaces audio-only processors (such as ``VADProcessor``) without dropping frames."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def describe_service(service: object) -> str:
    cls_name = type(service).__name__
    model = seams.service_model(service)
    return f"{cls_name}({model})" if model else cls_name
