"""Shared scripted speech-to-speech realtime server driving both LiveKit and Pipecat."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ...core.ledger import Ledger
from ...core.timebase import to_seconds, to_us
from ...core.unicode import has_transcript
from ..model import Claim, Policy, Replies, ToolCall
from ..timing import WorldOrigin, sleep_until
from ..voice import SHORTEST, StampTable
from .activity import Activity, Schedule
from .faults import FaultPlan
from .model import claim_spans, identified_calls, prepare_reply, reply_for
from .realtime_history import AssistantItem, RealtimeHistory
from .stt import Transcript, transcripts
from .user import UserSpeech, _check_speeches
from .vad import Detection, detections
from .voice import Synthesis

SAMPLE_RATE = 24_000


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
        faults: FaultPlan | None = None,
        sample_rate: int = SAMPLE_RATE,
        seconds_per_letter: float = 0.06,
        tts_ttfb: float = 0.2,
        tts_synthesis_rate: float = 2.0,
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
        plan = faults or FaultPlan()
        self._faults = plan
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
        self.tts_synthesis_rate = tts_synthesis_rate
        self._ttft_override = dict(ttft_us if ttft_us is not None else plan.ttft_us)
        self._duration_override = dict(duration_us if duration_us is not None else plan.duration_us)
        self._ttfb_override = dict(ttfb_us if ttfb_us is not None else plan.ttfb_us)
        self._trailing = dict(
            trailing_interim if trailing_interim is not None else plan.trailing_interim
        )
        self._revise = dict(revise if revise is not None else plan.revise)
        self._reconnect_delay = dict(
            reconnect_delay if reconnect_delay is not None else plan.reconnect_delay
        )
        self._early_eou = dict(early_eou if early_eou is not None else plan.early_eou)
        self._late_eou = dict(late_eou if late_eou is not None else plan.late_eou)
        self._vad_min_speech_us = vad_min_speech_us
        self._vad_min_silence_us = vad_min_silence_us

        self.table = StampTable(sample_rate=sample_rate)
        self.activity = Activity()
        last_us = max((ev.at_us for ev in self.timeline()), default=0)
        self.schedule = _RealtimeSchedule(last_us)
        if not self._speeches:
            self.schedule.finish()
        self.replies = Replies()
        self._history = RealtimeHistory(ledger)
        self.delivered = self._history.delivered
        self.truncations = self._history.truncations
        self._recorded_faults: set[tuple[str, int]] = set()
        self._calls = 0
        self._utterances = 0
        self._event_seq = 0
        self._call_ids: set[str] = set()
        self._needs_reconnect = False
        self._reconnects = 0
        self._speech_segment: dict[int, int] = self._build_speech_segments()
        self._seg_ended: set[int] = set()
        self._seg_has_final: set[int] = set()
        self._seg_triggered: set[int] = set()

    def next_utterance(self) -> int:
        """Allocate the next utterance number shared with supplied audio."""
        self._utterances += 1
        return self._utterances

    def _build_speech_segments(self) -> dict[int, int]:
        mapping: dict[int, int] = {}
        seg = 0
        start_speech: int | None = None
        for det in detections(
            self._speeches,
            self._vad_min_speech_us,
            self._vad_min_silence_us,
            early_eou=self._early_eou,
            late_eou=self._late_eou,
        ):
            if det.kind == "start":
                seg += 1
                start_speech = det.speech
            elif det.kind == "end" and start_speech is not None:
                for idx in range(start_speech, det.speech + 1):
                    mapping[idx] = seg
                start_speech = None
        return mapping

    def _trigger_segment(self, speech: int) -> bool:
        seg = self._speech_segment.get(speech)
        if seg is None:
            return False
        if seg in self._seg_ended and seg in self._seg_has_final and seg not in self._seg_triggered:
            self._seg_triggered.add(seg)
            return True
        return False

    def on_vad_end(self, speech: int) -> bool:
        """Record a server-VAD segment end; return True when the segment should now respond."""
        seg = self._speech_segment.get(speech)
        if seg is not None:
            self._seg_ended.add(seg)
        return self._trigger_segment(speech)

    def on_final(self, speech: int, text: str) -> bool:
        """Record a final speech transcript; return True when its VAD segment should respond."""
        seg = self._speech_segment.get(speech)
        if seg is not None and text.strip():
            self._seg_has_final.add(seg)
        return self._trigger_segment(speech)

    def record_user_interim(self, speech_index: int, text: str) -> None:
        if text:
            self._ledger.append("world", "user.transcript_interim", speech=speech_index, text=text)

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
        if self._utterances > 0:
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
            trailing_interim=self._trailing,
            revise=self._revise,
        ):
            assert isinstance(tr, Transcript)
            if not has_transcript(tr.text):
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
        return self._history.record_user_speech(speech_index, transcript, item_id=item_id)

    def upsert_item(self, item: dict[str, Any]) -> None:
        self._history.upsert_item(item)

    def sync_items(
        self, items: list[dict[str, Any]], *, removed_ids: set[str] | None = None
    ) -> None:
        self._history.sync_items(items, removed_ids=removed_ids)

    @property
    def history(self) -> RealtimeHistory:
        return self._history

    def upsert_external_item(self, entry: dict[str, Any] | None) -> None:
        self._history.upsert_external_item(entry)

    def truncate(self, item_id: str, audio_end_ms: int) -> str | None:
        return self._history.truncate(item_id, audio_end_ms)

    def history_items(self) -> list[dict[str, Any]]:
        return self._history.items()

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
        items = (
            copy.deepcopy(items_override) if items_override is not None else self.history_items()
        )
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

        eff = prepare_reply(
            call,
            reply,
            tool_calls,
            claims,
            items,
            ttft=self._ttft_override,
            durations=self._duration_override,
            faults=self._faults,
        )
        if eff.fault_injected is not None:
            self.record_fault(*eff.fault_injected)
        self._ledger.append(
            "llm",
            "llm.response",
            call=call,
            text=eff.text,
            tool_calls=[
                {"name": t.name, "arguments": t.arguments, "call_id": t.call_id or ""}
                for t in eff.tool_calls
            ],
            claims=eff.claims,
            ttft_us=eff.ttft_us,
            duration_us=eff.duration_us,
            usage=eff.usage,
        )
        self.replies.texts[call] = eff.text
        self.replies.tool_calls.update(
            (t.call_id, call) for t in eff.tool_calls if t.call_id is not None
        )

        item_id = f"rt_msg_{call}"
        response_id = f"rt_resp_{call}"
        utterance: int | None = None
        word_chunks: list[tuple[str, bytes, int]] = []
        ttfb_us = self._ttfb_us

        words = eff.text.split()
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
            self._history.note_assistant_item(
                AssistantItem(
                    item_id=item_id,
                    call=call,
                    utterance=utterance,
                    full_text=eff.text,
                    words=words,
                    word_end_ms=word_end_ms,
                )
            )
            self.upsert_item(
                {
                    "type": "message",
                    "id": item_id,
                    "role": "assistant",
                    "text": eff.text,
                    "interrupted": False,
                    "parts": [{"call": call, "utterance": None, "from": 0, "to": len(eff.text)}],
                }
            )
        for tc in eff.tool_calls:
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
            text=eff.text,
            word_chunks=word_chunks,
            tool_calls=eff.tool_calls,
            ttft_us=eff.ttft_us,
            duration_us=eff.duration_us,
            ttfb_us=ttfb_us,
            usage=eff.usage,
            stall_us=eff.stall_us,
            incomplete=eff.incomplete,
            tts_burst=utterance is not None and utterance in self._faults.tts_burst,
            tts_stall_us=self._faults.tts_stall.get(utterance) if utterance is not None else None,
            drop_words=utterance is not None and utterance in self._faults.drop_word_events,
            drop_word_cutoff_us=self._faults.drop_word_events.get(utterance)
            if utterance is not None
            else None,
        )


__all__ = [
    "SAMPLE_RATE",
    "Claim",
    "RealtimeResponse",
    "ScriptedRealtimeServer",
    "ServerTimelineEvent",
]
