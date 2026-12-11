"""OpenAI GA Realtime wire-format event generator backed by ``ScriptedRealtimeServer``."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any

from ...core.unicode import has_transcript
from ..clock import now_us
from ..timing import sleep_until
from .voice import VoicePacer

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
    with server.activity.working():
        await server.maybe_reconnect()
        t0 = now_us()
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
            msg_item = {
                "id": resp.item_id,
                "object": "realtime.item",
                "type": "message",
                "role": "assistant",
                "status": "in_progress",
                "content": [],
            }
            yield {
                "event_id": server.next_event_id(),
                "type": "response.output_item.added",
                "response_id": resp.response_id,
                "output_index": 0,
                "item": msg_item,
            }
            committed_item = False
            yield {
                "event_id": server.next_event_id(),
                "type": "conversation.item.added",
                "item": msg_item,
            }
            if resp.drop_words and resp.utterance is not None:
                server.record_fault(
                    "tts.drop_word_events", resp.utterance, resp.drop_word_cutoff_us
                )
            pacer = VoicePacer(
                t0_us=t0,
                ttfb_us=max(resp.ttfb_us, resp.ttft_us),
                sample_rate=server.sample_rate,
                rate=server.tts_synthesis_rate,
                burst=resp.tts_burst,
                stall_us=resp.tts_stall_us,
            )

            def _on_pacing_fault(of: str, us: int | None) -> None:
                if resp.utterance is not None:
                    server.record_fault(of, resp.utterance, us)

            prev_end_ms = 0
            for idx, (word, pcm, end_ms) in enumerate(resp.word_chunks):
                prefix = "" if idx == 0 else " "
                word_start_us = prev_end_ms * 1000
                prev_end_ms = end_ms
                if "audio" in modalities:
                    keep_transcript = not resp.drop_words or (
                        resp.drop_word_cutoff_us is not None
                        and word_start_us < resp.drop_word_cutoff_us
                    )
                    sent_word_transcript = False
                    async for piece in pacer.chunks(pcm, _on_pacing_fault):
                        if not committed_item:
                            committed_item = True
                            server.commit_assistant_item(resp)
                        if keep_transcript and not sent_word_transcript:
                            sent_word_transcript = True
                            yield {
                                "event_id": server.next_event_id(),
                                "type": "response.output_audio_transcript.delta",
                                "response_id": resp.response_id,
                                "item_id": resp.item_id,
                                "output_index": 0,
                                "content_index": 0,
                                "delta": f"{prefix}{word}",
                            }
                        b64 = base64.b64encode(piece).decode("ascii")
                        yield {
                            "event_id": server.next_event_id(),
                            "type": "response.output_audio.delta",
                            "response_id": resp.response_id,
                            "item_id": resp.item_id,
                            "output_index": 0,
                            "content_index": 0,
                            "delta": b64,
                        }
                else:
                    if not committed_item:
                        committed_item = True
                        server.commit_assistant_item(resp)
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
            yield {
                "event_id": server.next_event_id(),
                "type": "response.output_item.done",
                "response_id": resp.response_id,
                "output_index": 0,
                "item": {
                    **msg_item,
                    "status": "incomplete" if resp.incomplete else "completed",
                },
            }
        await server.await_tool_calls_due(t0, resp, stalled=stalled)
        for out_idx, tc in enumerate(resp.tool_calls, start=1 if resp.word_chunks else 0):
            fc_id = server.commit_function_call(tc)
            fc_item = {
                "id": fc_id,
                "object": "realtime.item",
                "type": "function_call",
                "call_id": tc.call_id or "",
                "name": tc.name,
                "arguments": "",
                "status": "in_progress",
            }
            yield {
                "event_id": server.next_event_id(),
                "type": "response.output_item.added",
                "response_id": resp.response_id,
                "output_index": out_idx,
                "item": fc_item,
            }
            yield {
                "event_id": server.next_event_id(),
                "type": "conversation.item.added",
                "item": fc_item,
            }
            yield {
                "event_id": server.next_event_id(),
                "type": "response.function_call_arguments.done",
                "response_id": resp.response_id,
                "item_id": fc_id,
                "output_index": out_idx,
                "call_id": tc.call_id or "",
                "name": tc.name,
                "arguments": tc.arguments,
            }
            yield {
                "event_id": server.next_event_id(),
                "type": "response.output_item.done",
                "response_id": resp.response_id,
                "output_index": out_idx,
                "item": {**fc_item, "arguments": tc.arguments, "status": "completed"},
            }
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


_PIPECAT_SAVED_PREFIX = "This is a previously saved conversation."
_PIPECAT_SAVED_SUFFIX = "This is the end of the previously saved conversation."


def openai_item_to_ledger(
    item: dict[str, Any],
    existing_items: list[dict[str, Any]],
    user_speech_by_id: dict[str, list[int]],
    *,
    failed_call_ids: AbstractSet[str] = frozenset(),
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
            "is_error": call_id in failed_call_ids,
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
        if role == "user" and _PIPECAT_SAVED_PREFIX in text and _PIPECAT_SAVED_SUFFIX in text:
            return None
        entry: dict[str, Any] = {
            "type": "message",
            "id": iid,
            "role": role,
            "text": text,
            "interrupted": False,
        }
        if role == "user":
            speeches = list(user_speech_by_id.get(iid, ())) if iid is not None else []
            if not speeches and has_transcript(text):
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
            if has_transcript(text):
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
