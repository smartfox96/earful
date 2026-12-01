"""OpenAI GA Realtime wire-format event generator backed by ``ScriptedRealtimeServer``."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from ..clock import now_us
from ..timing import sleep_until

if TYPE_CHECKING:
    from .realtime import RealtimeResponse, ScriptedRealtimeServer

CHUNK_MS = 20  # 20 ms int16 mono PCM frames


def dump_event(event: dict[str, Any]) -> str:
    return json.dumps(event, separators=(",", ":"))


async def stream_openai_events(
    server: ScriptedRealtimeServer,
    resp: RealtimeResponse,
    *,
    output_modalities: list[str] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield OpenAI GA Realtime server JSON events for ``resp`` on the virtual clock."""
    modalities = output_modalities or ["audio"]
    t0 = now_us()
    with server.activity.working():
        await server.maybe_reconnect()
        if resp.ttft_us > 0:
            await sleep_until(t0, resp.ttft_us)
        yield {
            "event_id": server.next_event_id(),
            "type": "response.created",
            "response": {
                "id": resp.response_id,
                "object": "realtime.response",
                "status": "in_progress",
            },
        }
        stalled = False
        if resp.word_chunks:
            yield {
                "event_id": server.next_event_id(),
                "type": "conversation.item.added",
                "item": {
                    "id": resp.item_id,
                    "type": "message",
                    "role": "assistant",
                    "status": "in_progress",
                    "content": [],
                },
            }
            if resp.ttfb_us > resp.ttft_us:
                await sleep_until(t0, resp.ttfb_us)
            chunk_bytes = (server.sample_rate * CHUNK_MS // 1000) * 2
            for idx, (word, pcm, _end_ms) in enumerate(resp.word_chunks):
                prefix = "" if idx == 0 else " "
                if "audio" in modalities:
                    for off in range(0, len(pcm), chunk_bytes):
                        b64 = base64.b64encode(pcm[off : off + chunk_bytes]).decode("ascii")
                        yield {
                            "event_id": server.next_event_id(),
                            "type": "response.output_audio.delta",
                            "response_id": resp.response_id,
                            "item_id": resp.item_id,
                            "output_index": 0,
                            "content_index": 0,
                            "delta": b64,
                        }
                    yield {
                        "event_id": server.next_event_id(),
                        "type": "response.output_audio_transcript.delta",
                        "response_id": resp.response_id,
                        "item_id": resp.item_id,
                        "output_index": 0,
                        "content_index": 0,
                        "delta": f"{prefix}{word}",
                    }
                else:
                    yield {
                        "event_id": server.next_event_id(),
                        "type": "response.output_text.delta",
                        "response_id": resp.response_id,
                        "item_id": resp.item_id,
                        "output_index": 0,
                        "content_index": 0,
                        "delta": f"{prefix}{word}",
                    }
                if idx == 0 and resp.stall_us is not None:
                    server.record_fault("llm.stall", resp.call, resp.stall_us)
                    await sleep_until(now_us(), resp.stall_us)
                    stalled = True
        if not stalled and resp.stall_us is not None:
            server.record_fault("llm.stall", resp.call, resp.stall_us)
            await sleep_until(now_us(), resp.stall_us)
        for out_idx, tc in enumerate(resp.tool_calls, start=1 if resp.word_chunks else 0):
            fc_id = f"rt_fc_{tc.call_id}"
            yield {
                "event_id": server.next_event_id(),
                "type": "conversation.item.added",
                "item": {
                    "id": fc_id,
                    "type": "function_call",
                    "call_id": tc.call_id or "",
                    "name": tc.name,
                    "arguments": "",
                    "status": "in_progress",
                },
            }
            yield {
                "event_id": server.next_event_id(),
                "type": "response.function_call_arguments.done",
                "response_id": resp.response_id,
                "item_id": fc_id,
                "output_index": out_idx,
                "call_id": tc.call_id or "",
                "arguments": tc.arguments,
            }
        if not resp.incomplete and resp.duration_us > 0:
            await sleep_until(t0, resp.duration_us + (resp.stall_us or 0))
        yield {
            "event_id": server.next_event_id(),
            "type": "response.done",
            "response": {
                "id": resp.response_id,
                "object": "realtime.response",
                "status": "incomplete" if resp.incomplete else "completed",
                "usage": {
                    "total_tokens": resp.usage["input_tokens"] + resp.usage["output_tokens"],
                    "input_tokens": resp.usage["input_tokens"],
                    "output_tokens": resp.usage["output_tokens"],
                },
            },
        }


def openai_item_to_ledger(
    item: dict[str, Any],
    existing_items: list[dict[str, Any]],
    user_speech_by_id: dict[str, list[int]],
) -> dict[str, Any] | None:
    """Convert an OpenAI Realtime ``conversation.item.create`` payload into a ledger item."""
    kind = item.get("type")
    iid = item.get("id")
    if kind == "function_call_output":
        call_id = str(item.get("call_id", ""))
        name = next(
            (
                it.get("name", "")
                for it in reversed(existing_items)
                if it.get("type") == "function_call" and it.get("call_id") == call_id
            ),
            "",
        )
        return {
            "type": "function_call_output",
            "id": iid,
            "call_id": call_id,
            "name": name,
            "output": str(item.get("output", "")),
            "is_error": False,
        }
    if kind == "function_call":
        return {
            "type": "function_call",
            "id": iid,
            "call_id": str(item.get("call_id", "")),
            "name": str(item.get("name", "")),
            "arguments": str(item.get("arguments", "{}")),
        }
    if kind == "message":
        role = item.get("role", "user")
        parts = item.get("content") or []
        text = " ".join(
            p.get("text") or p.get("transcript") or ""
            for p in parts
            if isinstance(p, dict) and (p.get("text") or p.get("transcript"))
        )
        entry: dict[str, Any] = {
            "type": "message",
            "id": iid,
            "role": role,
            "text": text,
            "interrupted": False,
        }
        if role == "user":
            speeches = list(user_speech_by_id.get(iid, ())) if iid is not None else []
            if not speeches and text:
                for prev in reversed(existing_items):
                    if (
                        prev.get("type") == "message"
                        and prev.get("role") == "user"
                        and prev.get("text") == text
                        and prev.get("speeches")
                    ):
                        speeches = list(prev["speeches"])
                        break
            entry["speeches"] = speeches
        elif role == "assistant":
            matched_parts: list[dict[str, Any]] = []
            if text:
                for prev in reversed(existing_items):
                    if (
                        prev.get("type") == "message"
                        and prev.get("role") == "assistant"
                        and prev.get("text") == text
                        and prev.get("parts")
                    ):
                        matched_parts = list(prev["parts"])
                        break
            entry["parts"] = matched_parts
        return entry
    return None


__all__ = ["CHUNK_MS", "dump_event", "openai_item_to_ledger", "stream_openai_events"]
