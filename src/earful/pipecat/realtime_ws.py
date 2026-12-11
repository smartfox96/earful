"""In-memory OpenAI GA Realtime WebSocket seam for Pipecat's ``OpenAIRealtimeLLMService``."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ..core.semantic_vad import parse_turn_detection
from ..scripted.ceilings import cancel
from ..scripted.parties.model import ToolSpec, validate_tool_calls, with_offered_tools
from ..scripted.parties.realtime import ScriptedRealtimeServer
from ..scripted.parties.realtime_wire import (
    dump_event,
    openai_item_to_ledger,
    stream_openai_events,
)
from . import seams
from .tools import ToolWitness


def _wire_tool_specs(raw_tools: Any) -> dict[str, ToolSpec] | None:
    if not isinstance(raw_tools, list):
        return None
    specs: dict[str, ToolSpec] = {}
    for entry in raw_tools:
        if isinstance(entry, dict) and entry.get("type") == "function":
            fn = entry.get("function", entry)
            if not isinstance(fn, dict):
                continue
            name = fn.get("name")
            if isinstance(name, str):
                params = fn.get("parameters")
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
        on_function_call: Any = None,
        on_turn_detection: Any = None,
        context: Any = None,
        sent_messages: list[dict[str, Any]] | None = None,
        received_messages: list[dict[str, Any]] | None = None,
    ) -> None:
        self._server = server
        self._on_call = on_call
        self._on_speech = on_speech
        self._on_function_call = on_function_call
        self._on_turn_detection = on_turn_detection
        self._witness = witness
        self._context = context
        self._incoming: asyncio.Queue[str | None] = asyncio.Queue()
        self._closed = False
        self._response_task: asyncio.Task[None] | None = None
        self._active_response_id: str | None = None
        self._active_output_items: list[dict[str, Any]] = []
        self._items_by_id: dict[str, dict[str, Any]] = {}
        self._output_modalities: list[str] = ["audio"]
        self._session_tools: list[dict[str, Any]] | None = None
        self._session_tool_choice: Any = None
        self.turn_detection_disabled = False
        self.sent_messages: list[dict[str, Any]] = (
            sent_messages if sent_messages is not None else []
        )
        self.received_messages: list[dict[str, Any]] = (
            received_messages if received_messages is not None else []
        )

    def push_server_event(self, payload: dict[str, Any]) -> None:
        if self._closed:
            return
        ptype = payload.get("type")
        if ptype == "response.created":
            resp_obj = payload.get("response")
            self._active_response_id = (
                str(resp_obj.get("id", "")) if isinstance(resp_obj, dict) else None
            )
            self._active_output_items = []
        elif ptype in ("conversation.item.added", "conversation.item.done"):
            item = payload.get("item")
            if isinstance(item, dict):
                item_id = item.get("id")
                if isinstance(item_id, str) and item_id:
                    self._items_by_id[item_id] = dict(item)
                if ptype == "conversation.item.added":
                    if self._active_response_id is not None and (
                        item.get("role") == "assistant" or item.get("type") == "function_call"
                    ):
                        self._active_output_items.append(dict(item))
                    if self._on_function_call is not None and item.get("type") == "function_call":
                        self._on_function_call(
                            str(item.get("call_id", "")), str(item.get("name", ""))
                        )
        elif ptype == "response.done":
            self._active_response_id = None
            self._active_output_items = []
        self.received_messages.append(payload)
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
        was_running = False
        if self._response_task is not None and not self._response_task.done():
            cancel(self._response_task)
            was_running = True
        self._response_task = None
        if was_running and self._active_response_id is not None and not self._closed:
            rid = self._active_response_id
            items = [{**it, "status": "incomplete"} for it in self._active_output_items]
            self.push_server_event(
                {
                    "event_id": self._server.next_event_id(),
                    "type": "response.done",
                    "response": {
                        "id": rid,
                        "object": "realtime.response",
                        "status": "cancelled",
                        "output": items,
                    },
                }
            )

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
        response_tools: list[dict[str, Any]] | None = None,
        response_tool_choice: Any = None,
    ) -> None:
        if self._closed:
            return
        self._cancel_response()
        ctx_offered = seams.offered_tool_specs(self._context) if self._context is not None else None
        offered = (
            _wire_tool_specs(response_tools)
            if response_tools is not None
            else (
                ctx_offered
                if ctx_offered is not None
                else (_wire_tool_specs(self._session_tools) if self._session_tools else None)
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
        schemas = (
            seams.openai_wire_tool_schemas(response_tools)
            if response_tools is not None
            else (
                seams.openai_tool_schemas(self._context)
                if ctx_offered is not None
                else seams.openai_wire_tool_schemas(self._session_tools)
            )
        )
        with with_offered_tools(schemas, tool_choice=tool_choice):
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
            async for evt in stream_openai_events(
                self._server, resp, output_modalities=self._output_modalities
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
                self._session_tools = sess.get("tools")
            if "tool_choice" in sess:
                self._session_tool_choice = sess.get("tool_choice")
            td_spec = parse_turn_detection(sess)
            if td_spec is not None:
                self.turn_detection_disabled = td_spec.mode == "disabled"
                self._server.set_turn_detection(td_spec)
                if self._on_turn_detection is not None:
                    self._on_turn_detection(td_spec)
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
                created = dict(item)
                if not created.get("id"):
                    created["id"] = f"rt_client_{len(self._items_by_id) + 1}"
                created.setdefault("object", "realtime.item")
                created.setdefault("status", "completed")
                entry = openai_item_to_ledger(
                    created,
                    self._server.history.raw_items,
                    self._server.history.user_speech_by_id,
                    failed_call_ids=(
                        self._witness.failed_call_ids | self._witness.cancelled_call_ids
                    ),
                )
                self._server.upsert_external_item(entry)
                self.push_server_event(
                    {
                        "event_id": self._server.next_event_id(),
                        "type": "conversation.item.added",
                        "item": created,
                    }
                )
                self.push_server_event(
                    {
                        "event_id": self._server.next_event_id(),
                        "type": "conversation.item.done",
                        "item": created,
                    }
                )
        elif kind == "conversation.item.retrieve":
            item_id = str(msg.get("item_id", ""))
            found_item = self._items_by_id.get(item_id)
            if found_item is not None:
                self.push_server_event(
                    {
                        "event_id": self._server.next_event_id(),
                        "type": "conversation.item.retrieved",
                        "item": dict(found_item),
                    }
                )
            else:
                self.push_server_event(
                    {
                        "event_id": self._server.next_event_id(),
                        "type": "error",
                        "error": {
                            "type": "invalid_request_error",
                            "code": "item_retrieve_invalid_item_id",
                            "message": f"Item {item_id!r} not found",
                            "event_id": msg.get("event_id") or f"rci_{item_id}",
                        },
                    }
                )
        elif kind == "conversation.item.delete":
            item_id = str(msg.get("item_id", ""))
            self._items_by_id.pop(item_id, None)
            self._server.history.sync_items([], removed_ids={item_id})
            self.push_server_event(
                {
                    "event_id": self._server.next_event_id(),
                    "type": "conversation.item.deleted",
                    "item_id": item_id,
                }
            )
        elif kind == "conversation.item.truncate":
            item_id = str(msg.get("item_id", ""))
            audio_end_ms = int(msg.get("audio_end_ms", 0))
            self._server.note_interrupted()
            self._server.truncate(item_id, audio_end_ms)
        elif kind == "response.create":
            resp_cfg = msg.get("response") or {}
            mods = resp_cfg.get("output_modalities") if isinstance(resp_cfg, dict) else None
            if isinstance(mods, list) and mods:
                self._output_modalities = list(mods)
            resp_tools = (
                resp_cfg.get("tools")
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
        if self._response_task is not None and not self._response_task.done():
            cancel(self._response_task)
        self._response_task = None
        self._active_response_id = None
        self._active_output_items = []
        self._incoming.put_nowait(None)

    def __aiter__(self) -> _InMemoryRealtimeWebSocket:
        return self

    async def __anext__(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item


__all__ = ["_InMemoryRealtimeWebSocket", "_wire_tool_specs"]
