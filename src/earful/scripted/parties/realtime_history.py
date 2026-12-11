"""Conversation item history and audio-truncation state for ``ScriptedRealtimeServer``."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from ...core.ledger import Ledger
from ..model import ToolCall
from .activity import Schedule


@dataclass
class RealtimeResponse:
    """One prepared server response: stamped word PCM chunks, transcript, and tool calls."""

    call: int
    response_id: str
    item_id: str
    utterance: int | None
    text: str
    word_chunks: list[tuple[str, bytes, int]]  # (word_text, pcm16_bytes, end_ms)
    tool_calls: list[ToolCall]
    ttft_us: int
    duration_us: int
    ttfb_us: int
    usage: dict[str, int]
    stall_us: int | None = None
    incomplete: bool = False
    tts_burst: bool = False
    tts_stall_us: int | None = None
    drop_word_cutoff_us: int | None = None
    drop_words: bool = False


@dataclass
class ServerTimelineEvent:
    at_us: int
    kind: str  # "vad_start", "vad_end", "interim", "final"
    speech: int
    text: str = ""
    fault: tuple[str, int, int | None] | None = None


class _RealtimeSchedule(Schedule):
    def __init__(self, last_us: int) -> None:
        super().__init__()
        self.last_us = last_us


@dataclass
class AssistantItem:
    item_id: str
    call: int
    utterance: int | None
    full_text: str
    words: list[str]
    word_end_ms: list[int]


@dataclass
class RealtimeHistory:
    """Tracks realtime server conversation items, user speech lineage, and truncations."""

    ledger: Ledger
    delivered: list[tuple[int, str]] = field(default_factory=list)
    truncations: list[tuple[str, int]] = field(default_factory=list)
    _recorded_finals: set[int] = field(default_factory=set)
    _items: list[dict[str, Any]] = field(default_factory=list)
    _assistant_meta: dict[str, AssistantItem] = field(default_factory=dict)
    _user_speech_by_id: dict[str, list[int]] = field(default_factory=dict)

    def note_assistant_item(self, meta: AssistantItem) -> None:
        self._assistant_meta[meta.item_id] = meta

    def record_user_speech(
        self, speech_index: int, transcript: str, *, item_id: str | None = None
    ) -> str:
        iid = item_id or f"rt_user_{speech_index}"
        if speech_index not in self._recorded_finals:
            self._recorded_finals.add(speech_index)
            self.delivered.append((speech_index, transcript))
            self.ledger.append(
                "world", "user.transcript_final", speech=speech_index, text=transcript
            )
        self._user_speech_by_id[iid] = [speech_index]
        self.upsert_item(
            {
                "type": "message",
                "id": iid,
                "role": "user",
                "text": transcript,
                "interrupted": False,
                "speeches": [speech_index],
            }
        )
        return iid

    def upsert_item(self, item: dict[str, Any]) -> None:
        item_copy = copy.deepcopy(item)
        iid = item_copy.get("id")
        if iid is not None:
            for idx, existing in enumerate(self._items):
                if existing.get("id") == iid:
                    # Preserve observed lineage when the framework updates an existing item.
                    if "parts" in existing and "parts" not in item_copy:
                        item_copy["parts"] = existing["parts"]
                    if "speeches" in existing and "speeches" not in item_copy:
                        item_copy["speeches"] = existing["speeches"]
                    self._items[idx] = item_copy
                    return
        self._items.append(item_copy)

    def sync_items(
        self, items: list[dict[str, Any]], *, removed_ids: set[str] | None = None
    ) -> None:
        if removed_ids:
            self._items = [it for it in self._items if it.get("id") not in removed_ids]
        by_id = {
            it["id"]: (idx, it) for idx, it in enumerate(self._items) if it.get("id") is not None
        }
        by_call_id = {
            it["call_id"]: (idx, it)
            for idx, it in enumerate(self._items)
            if it.get("type") == "function_call" and it.get("call_id")
        }
        consumed: set[int] = set()
        ordered: list[tuple[int | None, dict[str, Any]]] = []
        for raw in items:
            item: dict[str, Any] = dict(copy.deepcopy(raw))
            iid = item.get("id")
            if (
                item.get("type") == "message"
                and item.get("role") == "user"
                and iid in self._user_speech_by_id
                and not item.get("speeches")
            ):
                item["speeches"] = list(self._user_speech_by_id[iid])
            matched: tuple[int, dict[str, Any]] | None = None
            if iid is not None and iid in by_id:
                matched = by_id[iid]
            elif item.get("type") == "function_call" and item.get("call_id") in by_call_id:
                matched = by_call_id[item["call_id"]]
            if matched is not None:
                old_idx, existing = matched
                consumed.add(old_idx)
                if "parts" in existing and "parts" not in item:
                    item["parts"] = existing["parts"]
                if "speeches" in existing and "speeches" not in item:
                    item["speeches"] = existing["speeches"]
                ordered.append((old_idx, item))
            else:
                ordered.append((None, item))
        # Preserve any server-only items not mentioned in ``items`` relative to matched items.
        rebuilt: list[dict[str, Any]] = []
        extra_after: dict[int | None, list[dict[str, Any]]] = {}
        last_consumed: int | None = None
        for idx, existing in enumerate(self._items):
            if idx in consumed:
                last_consumed = idx
            else:
                extra_after.setdefault(last_consumed, []).append(existing)
        rebuilt.extend(extra_after.get(None, ()))
        for matched_idx, item in ordered:
            rebuilt.append(item)
            if matched_idx is not None:
                rebuilt.extend(extra_after.get(matched_idx, ()))
        self._items = rebuilt

    @property
    def raw_items(self) -> list[dict[str, Any]]:
        """Read-only view of current items for protocol-specific converters."""
        return self._items

    @property
    def user_speech_by_id(self) -> dict[str, list[int]]:
        """Mapping from user message item id to observed speech indices."""
        return self._user_speech_by_id

    def upsert_external_item(self, entry: dict[str, Any] | None) -> None:
        """Upsert a protocol-converted item while avoiding duplicate user speech entries."""
        if entry is None:
            return
        if entry.get("type") == "message" and entry.get("role") == "user":
            speeches = entry.get("speeches") or []
            if speeches and any(
                it.get("type") == "message"
                and it.get("role") == "user"
                and it.get("speeches") == speeches
                for it in self._items
            ):
                return
        self.upsert_item(entry)

    def truncate(self, item_id: str, audio_end_ms: int) -> str | None:
        """Record ``realtime.truncated`` and trim server-held assistant text to ``audio_end_ms``."""
        end_ms = max(0, int(audio_end_ms))
        meta = self._assistant_meta.get(item_id)
        call = meta.call if meta is not None else None
        utterance = meta.utterance if meta is not None else None
        self.truncations.append((item_id, end_ms))
        self.ledger.append(
            "llm",
            "realtime.truncated",
            item_id=item_id,
            audio_end_ms=end_ms,
            call=call,
            utterance=utterance,
        )
        if meta is None:
            return None
        # Keep every word that started before audio_end_ms (accurate word boundary trim).
        kept: list[str] = []
        prev_ms = 0
        for word, w_end in zip(meta.words, meta.word_end_ms):
            if end_ms > prev_ms:
                kept.append(word)
            prev_ms = w_end
        trimmed = " ".join(kept)
        for item in self._items:
            if item.get("id") == item_id:
                item["text"] = trimmed
                item["interrupted"] = True
                if item.get("parts"):
                    first, *rest = item["parts"]
                    item["parts"] = [{**first, "to": len(trimmed)}, *rest]
                break
        return trimmed

    def items(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._items)

    def commit_assistant_item(self, item_id: str, call: int, text: str) -> None:
        self.upsert_item(
            {
                "type": "message",
                "id": item_id,
                "role": "assistant",
                "text": text,
                "interrupted": False,
                "parts": [{"call": call, "utterance": None, "from": 0, "to": len(text)}],
            }
        )

    def commit_function_call(self, call_id: str | None, name: str, arguments: str) -> str:
        fc_id = f"rt_fc_{call_id}"
        self.upsert_item(
            {
                "type": "function_call",
                "id": fc_id,
                "name": name,
                "arguments": arguments,
                "call_id": call_id or "",
            }
        )
        return fc_id


__all__ = [
    "AssistantItem",
    "RealtimeHistory",
    "RealtimeResponse",
    "ServerTimelineEvent",
    "_RealtimeSchedule",
]
