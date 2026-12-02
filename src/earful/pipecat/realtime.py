"""Virtualize Pipecat's ``OpenAIRealtimeLLMService`` at its WebSocket transport seam."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.frames.frames import (
    Frame,
    FunctionCallCancelFrame,
    LLMFullResponseStartFrame,
    StartFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from ..scripted.ceilings import cancel
from ..scripted.clock import now_us
from ..scripted.parties.model import ToolSpec, validate_tool_calls
from ..scripted.parties.realtime import (
    ScriptedRealtimeServer,
    ServerTimelineEvent,
    dump_event,
)
from ..scripted.timing import WorldOrigin
from . import seams
from .memory import CALL, SPEECH
from .tools import ToolWitness


def _wire_tool_specs(raw_tools: Any) -> dict[str, ToolSpec] | None:
    if not isinstance(raw_tools, list):
        return None
    specs: dict[str, ToolSpec] = {}
    for entry in raw_tools:
        if isinstance(entry, dict) and entry.get("type") == "function":
            name = entry.get("name")
            if isinstance(name, str):
                params = entry.get("parameters")
                props = params.get("properties") if isinstance(params, dict) else None
                req = params.get("required") if isinstance(params, dict) else ()
                specs[name] = ToolSpec(
                    name=name,
                    properties=frozenset(props) if isinstance(props, dict) else None,
                    required=frozenset(req) if isinstance(req, list) else frozenset(),
                )
    return specs


class _InMemoryRealtimeWebSocket:
    """In-memory async-iterable WebSocket wired straight to ``ScriptedRealtimeServer``."""

    def __init__(
        self,
        server: ScriptedRealtimeServer,
        *,
        on_call: Any,
        on_speech: Any,
        witness: ToolWitness,
        context: Any = None,
        sent_messages: list[dict[str, Any]] | None = None,
    ) -> None:
        self._server = server
        self._on_call = on_call
        self._on_speech = on_speech
        self._witness = witness
        self._context = context
        self._incoming: asyncio.Queue[str | None] = asyncio.Queue()
        self._closed = False
        self._response_task: asyncio.Task[None] | None = None
        self._output_modalities: list[str] = ["audio"]
        self._session_tools: dict[str, ToolSpec] | None = None
        self._session_tool_choice: Any = None
        self.turn_detection_disabled = False
        self.sent_messages: list[dict[str, Any]] = (
            sent_messages if sent_messages is not None else []
        )

    def push_server_event(self, payload: dict[str, Any]) -> None:
        if not self._closed:
            self._incoming.put_nowait(dump_event(payload))

    def start_session(self) -> None:
        self.push_server_event(
            {
                "event_id": self._server.next_event_id(),
                "type": "session.created",
                "session": {
                    "type": "realtime",
                    "model": "gpt-realtime-2.1",
                    "output_modalities": ["audio"],
                },
            }
        )

    def _cancel_response(self) -> None:
        if self._response_task is not None and not self._response_task.done():
            cancel(self._response_task)
        self._response_task = None

    def on_speech_started(self, *, had_response: bool) -> None:
        """Server VAD cancels any active response when user speech begins."""
        if self._response_task is not None and not self._response_task.done():
            self._cancel_response()
            self._server.note_interrupted()
        elif had_response:
            self._server.note_interrupted()

    def trigger_response(
        self,
        *,
        response_tools: dict[str, ToolSpec] | None = None,
        response_tool_choice: Any = None,
    ) -> None:
        if self._closed:
            return
        self._cancel_response()
        ctx_offered = seams.offered_tool_specs(self._context) if self._context is not None else None
        offered = (
            response_tools
            if response_tools is not None
            else (
                ctx_offered
                if ctx_offered is not None
                else (self._session_tools if self._session_tools else None)
            )
        )
        ctx_choice = seams.context_tool_choice(self._context) if self._context is not None else None
        tool_choice = (
            response_tool_choice
            if response_tool_choice is not None
            else (
                self._session_tool_choice if self._session_tool_choice is not None else ctx_choice
            )
        )
        resp = self._server.prepare_response(
            validate_calls=lambda calls: validate_tool_calls(
                calls,
                registered=self._witness.names,
                has_catchall="*" in self._witness.names,
                offered=offered,
                offer_owner="context",
                tool_choice=tool_choice,
            )
        )
        self._on_call(resp.call)

        async def _stream() -> None:
            async for evt in self._server.stream_openai_events(
                resp, output_modalities=self._output_modalities
            ):
                if self._closed:
                    return
                self.push_server_event(evt)

        self._response_task = asyncio.ensure_future(_stream())

    async def send(self, raw: str) -> None:
        if self._closed:
            return
        msg = json.loads(raw)
        self.sent_messages.append(msg)
        kind = msg.get("type")
        if kind == "session.update":
            sess = msg.get("session") or {}
            mods = sess.get("output_modalities")
            if isinstance(mods, list) and mods:
                self._output_modalities = list(mods)
            if "tools" in sess:
                self._session_tools = _wire_tool_specs(sess.get("tools"))
            if "tool_choice" in sess:
                self._session_tool_choice = sess.get("tool_choice")
            audio = sess.get("audio") or {}
            inp = audio.get("input") if isinstance(audio, dict) else None
            if isinstance(inp, dict) and "turn_detection" in inp:
                self.turn_detection_disabled = inp["turn_detection"] is None
            self.push_server_event(
                {
                    "event_id": self._server.next_event_id(),
                    "type": "session.updated",
                    "session": {
                        "type": "realtime",
                        "model": sess.get("model") or "gpt-realtime-2.1",
                        "output_modalities": self._output_modalities,
                    },
                }
            )
        elif kind == "conversation.item.create":
            item = msg.get("item")
            if isinstance(item, dict):
                self._server.upsert_openai_item(item)
        elif kind == "conversation.item.truncate":
            item_id = str(msg.get("item_id", ""))
            audio_end_ms = int(msg.get("audio_end_ms", 0))
            self._server.truncate(item_id, audio_end_ms)
        elif kind == "response.create":
            resp_cfg = msg.get("response") or {}
            mods = resp_cfg.get("output_modalities") if isinstance(resp_cfg, dict) else None
            if isinstance(mods, list) and mods:
                self._output_modalities = list(mods)
            resp_tools = (
                _wire_tool_specs(resp_cfg.get("tools"))
                if isinstance(resp_cfg, dict) and "tools" in resp_cfg
                else None
            )
            resp_choice = (
                resp_cfg.get("tool_choice")
                if isinstance(resp_cfg, dict) and "tool_choice" in resp_cfg
                else None
            )
            self.trigger_response(response_tools=resp_tools, response_tool_choice=resp_choice)
        elif kind == "response.cancel":
            self._server.note_interrupted()
            self._cancel_response()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._cancel_response()
        self._incoming.put_nowait(None)

    def __aiter__(self) -> _InMemoryRealtimeWebSocket:
        return self

    async def __anext__(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item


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
        self._witnessed: list[object] = []
        self._last_call: int | None = None
        self._last_speech: int | None = None
        self.server_vad = not seams.realtime_turn_detection_disabled(service)
        self._sent_messages: list[dict[str, Any]] = []

    @property
    def sent_messages(self) -> list[dict[str, Any]]:
        """Client WebSocket JSON messages sent by the realtime service."""
        return list(self._sent_messages)

    def install(self) -> None:
        self.witness_tools()
        self._wrap_dynamic_tools()
        seams.attach_realtime_transport(self.service, self._connect, self._disconnect)
        self._wrap_frames()

    def witness_tools(self, advertised: Any = None) -> None:
        functions, cancel_set = seams.registered(self.service), seams.cancel_tools(self.service)
        if advertised is not None:
            seams.sync_handlers(self.service, advertised)
        for name, item in functions.items():
            if name in cancel_set or item.handler in self._witnessed:
                continue
            if isinstance(item.handler, DirectFunctionWrapper):
                item.handler.function = self._witness.wrap(item.handler.function, direct=True)
                self._witnessed.append(item.handler)
            else:
                item.handler = self._witness.wrap(item.handler)
                self._witnessed.append(item.handler)
        self._witness.names = {name or "*" for name in functions if name not in cancel_set}

    def _wrap_dynamic_tools(self) -> None:
        orig_reg = self.service.register_function
        orig_direct = self.service.register_direct_function

        def register_function(*args: Any, **kwargs: Any) -> Any:
            res = orig_reg(*args, **kwargs)
            self.witness_tools()
            return res

        def register_direct_function(*args: Any, **kwargs: Any) -> Any:
            res = orig_direct(*args, **kwargs)
            self.witness_tools()
            return res

        self.service.register_function = register_function
        self.service.register_direct_function = register_direct_function

    def _wrap_frames(self) -> None:
        orig_process = self.service.process_frame
        orig_push = self.service.push_frame

        async def process_frame(frame: Frame, direction: FrameDirection) -> None:
            await orig_process(frame, direction)
            if isinstance(frame, StartFrame) and self.server_vad and self._timeline_task is None:
                self._timeline_task = asyncio.ensure_future(self._drive_server_vad())

        async def push_frame(
            frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM
        ) -> None:
            if isinstance(frame, LLMFullResponseStartFrame) and self._last_call is not None:
                frame.metadata.setdefault(CALL, self._last_call)
            elif (
                isinstance(frame, TranscriptionFrame)
                and self._last_speech is not None
                and SPEECH not in frame.metadata
            ):
                frame.metadata[SPEECH] = self._last_speech
            elif (
                isinstance(frame, FunctionCallCancelFrame)
                and direction is FrameDirection.DOWNSTREAM
            ):
                self._witness.cancelled_call_ids.add(frame.tool_call_id)
            await orig_push(frame, direction)

        self.service.process_frame = process_frame
        self.service.push_frame = push_frame

    async def _connect(self) -> None:
        ws = _InMemoryRealtimeWebSocket(
            self.server,
            on_call=self._set_call,
            on_speech=self._set_speech,
            witness=self._witness,
            context=self._context,
            sent_messages=self._sent_messages,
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

    async def _drive_server_vad(self) -> None:
        self._origin.mark("pipeline", now_us())
        assert self._origin.t0_us is not None
        vad_ended: set[int] = set()
        finals: set[int] = set()
        triggered: set[int] = set()

        def _maybe_respond(ws: _InMemoryRealtimeWebSocket, speech: int) -> None:
            if (
                not ws.turn_detection_disabled
                and speech in vad_ended
                and speech in finals
                and speech not in triggered
            ):
                triggered.add(speech)
                ws.trigger_response()

        async def _on_event(ev: ServerTimelineEvent) -> None:
            ws = self._ws
            if ws is None or self._left.is_set():
                return
            if ev.kind == "vad_start":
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
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "input_audio_buffer.speech_stopped",
                        "audio_end_ms": ev.at_us // 1000,
                        "item_id": f"rt_user_{ev.speech}",
                    }
                )
                vad_ended.add(ev.speech)
                _maybe_respond(ws, ev.speech)
            elif ev.kind == "interim":
                ws.push_server_event(
                    {
                        "event_id": self.server.next_event_id(),
                        "type": "conversation.item.input_audio_transcription.delta",
                        "item_id": f"rt_user_{ev.speech}",
                        "content_index": 0,
                        "delta": ev.text,
                    }
                )
            elif ev.kind == "final":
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
                finals.add(ev.speech)
                _maybe_respond(ws, ev.speech)

        try:
            await self.server.drive_timeline(
                self._origin.t0_us, _on_event, stopped=lambda: self._left.is_set()
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.server.record_error(f"realtime timeline failed: {type(exc).__name__}: {exc}")


__all__ = ["PipecatRealtimeBridge"]
