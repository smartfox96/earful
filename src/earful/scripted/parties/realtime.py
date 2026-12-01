"""Shared scripted speech-to-speech realtime server driving both LiveKit and Pipecat."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from ...core.ledger import Ledger
from ...core.timebase import to_seconds, to_us
from ..model import Claim, Policy, Replies, ToolCall
from ..timing import WorldOrigin, sleep_until
from ..voice import SHORTEST, StampTable
from .activity import Activity, Schedule
from .model import claim_spans, identified_calls, reply_for
from .realtime_wire import CHUNK_MS, dump_event, openai_item_to_ledger, stream_openai_events
from .stt import Transcript, transcripts
from .user import UserSpeech, _check_speeches
from .vad import Detection, detections
from .voice import Synthesis

SAMPLE_RATE = 24_000


@dataclass
class _AssistantItem:
    item_id: str
    call: int
    utterance: int | None
    full_text: str
    words: list[str]
    word_end_ms: list[int]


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


class ScriptedRealtimeServer:
    """Deterministic in-memory OpenAI Realtime S2S server driven by a standard Earful Case."""

    def __init__(
        self,
        ledger: Ledger,
        policy: Policy,
        errors: list[str],
        speeches: list[UserSpeech],
        origin: WorldOrigin,
        *,
        sample_rate: int = SAMPLE_RATE,
        seconds_per_letter: float = 0.06,
        tts_ttfb: float = 0.2,
        ttft_us: dict[int, int] | None = None,
        duration_us: dict[int, int] | None = None,
        ttfb_us: dict[int, int] | None = None,
        trailing_interim: dict[int, int] | None = None,
        revise: dict[int, int] | None = None,
        reconnect_delay: dict[int, int] | None = None,
        early_eou: dict[int, int] | None = None,
        late_eou: dict[int, int] | None = None,
        vad_min_speech_us: int = 50_000,
        vad_min_silence_us: int = 500_000,
    ) -> None:
        self._ledger = ledger
        self._policy = policy
        self._errors = errors
        self._speeches = _check_speeches(speeches)
        self._origin = origin
        self.sample_rate = sample_rate
        self._letter_us = to_us(seconds_per_letter)
        if (sample_rate * self._letter_us + 500_000) // 1_000_000 < SHORTEST:
            raise ValueError(f"seconds_per_letter is shorter than {SHORTEST} audio samples")
        self._ttfb_us = to_us(tts_ttfb)
        self._ttft_override = dict(ttft_us or {})
        self._duration_override = dict(duration_us or {})
        self._ttfb_override = dict(ttfb_us or {})
        self._trailing = dict(trailing_interim or {})
        self._revise = dict(revise or {})
        self._reconnect_delay = dict(reconnect_delay or {})
        self._early_eou = dict(early_eou or {})
        self._late_eou = dict(late_eou or {})
        self._vad_min_speech_us = vad_min_speech_us
        self._vad_min_silence_us = vad_min_silence_us

        self.table = StampTable(sample_rate=sample_rate)
        self.activity = Activity()
        last_us = max((ev.at_us for ev in self.timeline()), default=0)
        self.schedule = _RealtimeSchedule(last_us)
        if not self._speeches:
            self.schedule.finish()
        self.replies = Replies()
        self.delivered: list[tuple[int, str]] = []
        self._recorded_finals: set[int] = set()
        self._recorded_faults: set[tuple[str, int]] = set()
        self._calls = 0
        self._utterances = 0
        self._event_seq = 0
        self._call_ids: set[str] = set()
        self._items: list[dict[str, Any]] = []
        self._assistant_meta: dict[str, _AssistantItem] = {}
        self._user_speech_by_id: dict[str, list[int]] = {}
        self._needs_reconnect = False
        self._reconnects = 0
        self.truncations: list[tuple[str, int]] = []

    def next_event_id(self) -> str:
        self._event_seq += 1
        return f"evt_rt_{self._event_seq}"

    def record_vad(self, kind: str, speech: int) -> None:
        self._ledger.append("world", f"user.vad_{kind}", speech=speech)

    def record_error(self, message: str) -> None:
        self._errors.append(message)

    def record_fault(self, of: str, nth: int, us: int | None) -> None:
        key = (of, nth)
        if key not in self._recorded_faults:
            self._recorded_faults.add(key)
            self._ledger.append("world", "provider.fault_injected", of=of, nth=nth, us=us)

    def note_interrupted(self) -> None:
        self._needs_reconnect = True

    async def maybe_reconnect(self) -> None:
        if not self._needs_reconnect:
            return
        self._needs_reconnect = False
        self._reconnects += 1
        delay_us = self._reconnect_delay.get(self._reconnects)
        if delay_us is not None:
            self.record_fault("tts.reconnect_delay", self._reconnects, delay_us)
            await asyncio.sleep(to_seconds(delay_us))

    def timeline(self) -> list[ServerTimelineEvent]:
        """Chronological VAD and transcript events for scripted user speeches."""
        if not self._speeches:
            return []
        out: list[ServerTimelineEvent] = []
        for det in detections(
            self._speeches,
            self._vad_min_speech_us,
            self._vad_min_silence_us,
            early_eou=self._early_eou,
            late_eou=self._late_eou,
        ):
            assert isinstance(det, Detection)
            out.append(
                ServerTimelineEvent(det.at_us, f"vad_{det.kind}", det.speech, fault=det.fault)
            )
        for tr in transcripts(
            self._speeches,
            chronological=True,
            trailing_interim=self._trailing,
            revise=self._revise,
        ):
            assert isinstance(tr, Transcript)
            if not tr.text:
                continue
            out.append(
                ServerTimelineEvent(
                    tr.at_us,
                    "final" if tr.final else "interim",
                    tr.speech,
                    text=tr.text,
                    fault=tr.fault,
                )
            )
        order = {"vad_start": 0, "interim": 1, "vad_end": 2, "final": 3}
        out.sort(key=lambda ev: (ev.at_us, order.get(ev.kind, 9), ev.speech))
        return out

    async def drive_timeline(
        self,
        origin_us: int,
        on_event: Callable[[ServerTimelineEvent], Any],
        *,
        stopped: Callable[[], bool] = lambda: False,
    ) -> None:
        try:
            for ev in self.timeline():
                await sleep_until(origin_us, ev.at_us)
                if stopped():
                    return
                if ev.fault is not None:
                    self.record_fault(*ev.fault)
                res = on_event(ev)
                if asyncio.iscoroutine(res):
                    await res
        finally:
            self.schedule.finish()

    def record_user_speech(
        self, speech_index: int, transcript: str, *, item_id: str | None = None
    ) -> str:
        iid = item_id or f"rt_user_{speech_index}"
        if speech_index not in self._recorded_finals:
            self._recorded_finals.add(speech_index)
            self.delivered.append((speech_index, transcript))
            self._ledger.append(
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
        by_call_id = {
            it["call_id"]: idx
            for idx, it in enumerate(self._items)
            if it.get("type") == "function_call" and it.get("call_id")
        }
        for raw in items:
            item = copy.deepcopy(raw)
            iid = item.get("id")
            if (
                item.get("type") == "message"
                and item.get("role") == "user"
                and iid in self._user_speech_by_id
                and not item.get("speeches")
            ):
                item["speeches"] = list(self._user_speech_by_id[iid])
            if (
                item.get("type") == "function_call"
                and item.get("call_id") in by_call_id
                and all(existing.get("id") != iid for existing in self._items)
            ):
                self._items[by_call_id[item["call_id"]]] = item
                continue
            self.upsert_item(item)

    def upsert_openai_item(self, item: dict[str, Any]) -> None:
        """Convert an OpenAI Realtime ``conversation.item.create`` payload into server history."""
        entry = openai_item_to_ledger(item, self._items, self._user_speech_by_id)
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
        self._ledger.append(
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
                    item["parts"][0]["to"] = len(trimmed)
                break
        return trimmed

    def history_items(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._items)

    def prepare_response(
        self,
        *,
        handle: int | None = None,
        step: int | None = None,
        agent: str | None = None,
        items_override: list[dict[str, Any]] | None = None,
        validate_calls: Callable[[list[ToolCall]], list[str]] | None = None,
    ) -> RealtimeResponse:
        """Log ``llm.request``, run policy, log ``llm.response`` + ``tts.synthesized``,
        and return stamped PCM audio + transcript + tool calls."""
        self._calls += 1
        call = self._calls
        items = copy.deepcopy(items_override if items_override is not None else self._items)
        self._ledger.append(
            "llm",
            "llm.request",
            call=call,
            handle=handle,
            step=step,
            agent=agent,
            items=items,
        )
        reply = reply_for(self._policy, items, self._errors, call)
        claims: list[dict[str, Any]] = claim_spans(reply, call, self._errors)
        tool_calls = list(identified_calls(call, reply.tool_calls, self._call_ids, self._errors))
        if validate_calls is not None:
            for wrong in validate_calls(tool_calls):
                self._errors.append(f"call {call}: {wrong}")

        ttft_us = self._ttft_override.get(call, to_us(reply.ttft))
        duration_us = self._duration_override.get(call, to_us(reply.duration))
        self._ledger.append(
            "llm",
            "llm.response",
            call=call,
            text=reply.text,
            tool_calls=[
                {"name": t.name, "arguments": t.arguments, "call_id": t.call_id or ""}
                for t in tool_calls
            ],
            claims=claims,
            ttft_us=ttft_us,
            duration_us=duration_us,
        )
        self.replies.texts[call] = reply.text
        self.replies.tool_calls.update(
            (t.call_id, call) for t in tool_calls if t.call_id is not None
        )

        item_id = f"rt_msg_{call}"
        response_id = f"rt_resp_{call}"
        utterance: int | None = None
        word_chunks: list[tuple[str, bytes, int]] = []
        ttfb_us = self._ttfb_us

        words = reply.text.split()
        if words:
            self._utterances += 1
            utterance = self._utterances
            ttfb_us = self._ttfb_override.get(utterance, self._ttfb_us)
            synth = Synthesis(
                number=utterance,
                ledger=self._ledger,
                table=self.table,
                sample_rate=self.sample_rate,
                letter_us=self._letter_us,
                ttfb_us=ttfb_us,
                call=call,
                part=self.replies.next_part(call),
                handle=handle,
            )
            cum_samples = 0
            word_end_ms: list[int] = []
            for word in words:
                pcm = synth.render(word)
                cum_samples += synth.word_samples[-1]
                end_ms = cum_samples * 1000 // self.sample_rate
                word_end_ms.append(end_ms)
                word_chunks.append((word, pcm, end_ms))
            synth.finish()
            self._assistant_meta[item_id] = _AssistantItem(
                item_id=item_id,
                call=call,
                utterance=utterance,
                full_text=reply.text,
                words=words,
                word_end_ms=word_end_ms,
            )
            self.upsert_item(
                {
                    "type": "message",
                    "id": item_id,
                    "role": "assistant",
                    "text": reply.text,
                    "interrupted": False,
                    "parts": [{"call": call, "utterance": None, "from": 0, "to": len(reply.text)}],
                }
            )
        for tc in tool_calls:
            self.upsert_item(
                {
                    "type": "function_call",
                    "id": f"rt_fc_{tc.call_id}",
                    "name": tc.name,
                    "arguments": tc.arguments,
                    "call_id": tc.call_id or "",
                }
            )
        return RealtimeResponse(
            call=call,
            response_id=response_id,
            item_id=item_id,
            utterance=utterance,
            text=reply.text,
            word_chunks=word_chunks,
            tool_calls=tool_calls,
            ttft_us=ttft_us,
            duration_us=duration_us,
            ttfb_us=ttfb_us,
        )

    def stream_openai_events(
        self,
        resp: RealtimeResponse,
        *,
        output_modalities: list[str] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield OpenAI GA Realtime server JSON events for ``resp`` on the virtual clock."""
        return stream_openai_events(self, resp, output_modalities=output_modalities)


__all__ = [
    "CHUNK_MS",
    "SAMPLE_RATE",
    "Claim",
    "RealtimeResponse",
    "ScriptedRealtimeServer",
    "ServerTimelineEvent",
    "dump_event",
]
