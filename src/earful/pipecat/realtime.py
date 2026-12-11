"""Virtualize Pipecat's ``OpenAIRealtimeLLMService`` at its WebSocket transport seam."""

from __future__ import annotations

import asyncio
from typing import Any

from pipecat.frames.frames import (
    Frame,
    FunctionCallCancelFrame,
    FunctionCallResultFrame,
    LLMContextFrame,
    LLMFullResponseStartFrame,
    LLMSetToolsFrame,
    LLMUpdateSettingsFrame,
    StartFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from ..core.ledger import Ledger
from ..core.semantic_vad import TurnDetectionSpec
from ..scripted import patches
from ..scripted.ceilings import cancel
from ..scripted.clock import now_us
from ..scripted.parties.realtime import (
    ScriptedRealtimeServer,
    ServerTimelineEvent,
)
from ..scripted.timing import WorldOrigin
from . import seams
from .memory import CALL, SPEECH
from .realtime_ws import _InMemoryRealtimeWebSocket
from .tools import ToolWitness, normalize_tool_list


class PipecatRealtimeBridge:
    """Binds an unmodified ``OpenAIRealtimeLLMService`` to ``ScriptedRealtimeServer``."""

    def __init__(
        self,
        service: Any,
        server: ScriptedRealtimeServer,
        origin: WorldOrigin,
        left: asyncio.Event,
        witness: ToolWitness,
        *,
        context: Any = None,
    ) -> None:
        self.service = service
        self.server = server
        self._origin = origin
        self._left = left
        self._witness = witness
        self._context = context
        self._ws: _InMemoryRealtimeWebSocket | None = None
        self._timeline_task: asyncio.Task[None] | None = None
        self._advertised: set[str] = set()
        self._effective_tools: Any = None
        self._registrations: seams.Registrations
        self._last_call: int | None = None
        self._last_speech: int | None = None
        self._missing_calls: set[str] = set()
        self.server_vad = not seams.realtime_turn_detection_disabled(service)
        self._sent_messages: list[dict[str, Any]] = []
        self._received_messages: list[dict[str, Any]] = []

    @property
    def sent_messages(self) -> list[dict[str, Any]]:
        """Client WebSocket JSON messages sent by the realtime service."""
        return list(self._sent_messages)

    @property
    def received_messages(self) -> list[dict[str, Any]]:
        """Server WebSocket JSON messages pushed to the realtime service."""
        return list(self._received_messages)

    def install(self, registrations: seams.Registrations) -> None:
        seams.keep_state(self.service)
        self._registrations = registrations
        advertised = seams.advertised_tools(self._context)
        self._registrations.witness(
            self.service, advertised, self._witness.wrap, self._publish_tools
        )
        self._prepare_tools(advertised)
        self._publish_tools()
        seams.wrap_missing_function_handler(self.service, self._note_missing_call)
        seams.attach_realtime_transport(self.service, self._connect, self._disconnect)
        self._wrap_frames()

    def _note_missing_call(self, call_id: str) -> None:
        self._missing_calls.add(call_id)
        self._witness.failed_call_ids.add(call_id)

    def _publish_tools(self) -> None:
        effective = (
            self._effective_tools
            if self._effective_tools is not None
            else seams.advertised_tools(self._context)
        )
        self._witness.publish(
            self._registrations.names(self.service) | self._advertised,
            effective,
        )

    def _prepare_tools(self, advertised: Any) -> None:
        if not advertised:
            advertised = normalize_tool_list(self.service.settings.session_properties)
        self._effective_tools = advertised
        self._advertised = set(self._witness.advertised(advertised))
        self._advertised.difference_update(seams.builtin_tool_names(self.service))

    def _wrap_frames(self) -> None:
        def _make_process(orig_process: Any) -> Any:
            async def process_frame(frame: Frame, direction: FrameDirection) -> None:
                updated_tools = False
                if isinstance(frame, LLMContextFrame):
                    self._prepare_tools(frame.context.tools)
                    updated_tools = True
                elif isinstance(frame, LLMSetToolsFrame):
                    self._prepare_tools(normalize_tool_list(frame))
                    updated_tools = True
                elif isinstance(frame, LLMUpdateSettingsFrame):
                    props = (
                        frame.delta.session_properties
                        if frame.delta is not None and hasattr(frame.delta, "session_properties")
                        else (
                            frame.settings.get("session_properties")
                            if isinstance(frame.settings, dict)
                            else None
                        )
                    )
                    if props is not None and hasattr(props, "tools") and props.tools:
                        self._prepare_tools(normalize_tool_list(props))
                        updated_tools = True
                await orig_process(frame, direction)
                if updated_tools:
                    self._advertised = {
                        name for name in self._advertised if self.service.has_function(name)
                    }
                    self._publish_tools()
                if (
                    isinstance(frame, StartFrame)
                    and self.server_vad
                    and self._timeline_task is None
                ):
                    self._timeline_task = asyncio.ensure_future(self._drive_server_vad())

            return process_frame

        def _make_push(orig_push: Any) -> Any:
            async def push_frame(
                frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM
            ) -> None:
                if (
                    isinstance(frame, LLMFullResponseStartFrame)
                    and self._last_call is not None
                    and CALL not in frame.metadata
                ):
                    patches.setitem(frame.metadata, CALL, self._last_call)
                elif (
                    isinstance(frame, TranscriptionFrame)
                    and self._last_speech is not None
                    and SPEECH not in frame.metadata
                ):
                    patches.setitem(frame.metadata, SPEECH, self._last_speech)
                elif (
                    isinstance(frame, FunctionCallResultFrame)
                    and direction is FrameDirection.DOWNSTREAM
                    and (frame.error or frame.tool_call_id in self._missing_calls)
                ):
                    self._witness.failed_call_ids.add(frame.tool_call_id)
                elif (
                    isinstance(frame, FunctionCallCancelFrame)
                    and direction is FrameDirection.DOWNSTREAM
                ):
                    self._witness.cancelled_call_ids.add(frame.tool_call_id)
                await orig_push(frame, direction)

            return push_frame

        seams.wrap_processor_frames(self.service, _make_process, _make_push)

    async def _connect(self) -> None:
        ws = _InMemoryRealtimeWebSocket(
            self.server,
            on_call=self._set_call,
            on_speech=self._set_speech,
            on_function_call=self._note_function_call,
            on_turn_detection=self._note_turn_detection,
            witness=self._witness,
            context=self._context,
            sent_messages=self._sent_messages,
            received_messages=self._received_messages,
        )
        self._ws = ws
        seams.install_realtime_websocket(self.service, ws)
        ws.start_session()

    async def _disconnect(self) -> None:
        if self._timeline_task is not None:
            cancel(self._timeline_task)
            self._timeline_task = None
        await seams.teardown_realtime_websocket(self.service)
        self._ws = None
        self.server.schedule.finish()

    def _set_call(self, call: int) -> None:
        self._last_call = call

    def _set_speech(self, speech: int) -> None:
        self._last_speech = speech

    def _note_function_call(self, call_id: str, name: str) -> None:
        if call_id and not self.service.has_function(name) and "*" not in self._witness.names:
            self._missing_calls.add(call_id)

    def _note_turn_detection(self, spec: TurnDetectionSpec) -> None:
        ledger: Ledger = self.server.history.ledger
        if ledger.events and spec.mode == "semantic_vad":
            ledger.append(
                "application",
                "app.config_changed",
                what="options",
                session={"extra_options": {"realtime_turn_detection": spec.to_json()}},
            )

    async def _drive_server_vad(self) -> None:
        self._origin.mark("pipeline", now_us())
        assert self._origin.t0_us is not None
        prev_interim: dict[int, str] = {}

        async def _on_event(ev: ServerTimelineEvent) -> None:
            ws = self._ws
            if ws is None or self._left.is_set():
                return
            if ev.kind == "vad_start":
                self.server.on_vad_start(ev.speech)
                if not ws.turn_detection_disabled:
                    ws.on_speech_started(had_response=self._last_call is not None)
                self.server.record_vad("start", ev.speech)
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "input_audio_buffer.speech_started",
                        "audio_start_ms": ev.at_us // 1000,
                        "item_id": f"rt_user_{ev.speech}",
                    }
                )
            elif ev.kind == "vad_end":
                self.server.record_vad("end", ev.speech)
                item_id = f"rt_user_{ev.speech}"
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "input_audio_buffer.speech_stopped",
                        "audio_end_ms": ev.at_us // 1000,
                        "item_id": item_id,
                    }
                )
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "input_audio_buffer.committed",
                        "previous_item_id": None,
                        "item_id": item_id,
                    }
                )
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "conversation.item.added",
                        "item": {
                            "id": item_id,
                            "object": "realtime.item",
                            "type": "message",
                            "status": "completed",
                            "role": "user",
                            "content": [{"type": "input_audio", "transcript": None}],
                        },
                    }
                )
                if not ws.turn_detection_disabled and self.server.on_vad_end(ev.speech):
                    ws.trigger_response()
            elif ev.kind == "interim":
                self.server.record_user_interim(ev.speech, ev.text)
                prev = prev_interim.get(ev.speech, "")
                delta = ev.text.removeprefix(prev)
                prev_interim[ev.speech] = ev.text
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "conversation.item.input_audio_transcription.delta",
                        "item_id": f"rt_user_{ev.speech}",
                        "content_index": 0,
                        "delta": delta,
                    }
                )
            elif ev.kind == "final":
                prev_interim.pop(ev.speech, None)
                iid = self.server.record_user_speech(ev.speech, ev.text)
                self._set_speech(ev.speech)
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "conversation.item.input_audio_transcription.completed",
                        "item_id": iid,
                        "content_index": 0,
                        "transcript": ev.text,
                    }
                )
                if not ws.turn_detection_disabled and self.server.on_final(ev.speech, ev.text):
                    ws.trigger_response()

        try:
            await self.server.drive_timeline(
                self._origin.t0_us, _on_event, stopped=lambda: self._left.is_set()
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.server.record_error(f"realtime timeline failed: {type(exc).__name__}: {exc}")


__all__ = ["PipecatRealtimeBridge"]
