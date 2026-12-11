"""Shared scripted speech-to-speech realtime server driving both LiveKit and Pipecat."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable
from typing import Any

from ...core.ledger import Ledger
from ...core.semantic_vad import TurnDetectionSpec, semantic_vad_wait_us
from ...core.timebase import to_seconds, to_us
from ...core.unicode import has_transcript
from ..clock import now_us
from ..model import Claim, Policy, Replies, ToolCall
from ..timing import WorldOrigin, sleep_until
from ..voice import SHORTEST, StampTable
from .activity import Activity
from .faults import FaultPlan
from .model import claim_spans, identified_calls, prepare_reply, reply_for
from .realtime_history import (
    AssistantItem,
    RealtimeHistory,
    RealtimeResponse,
    ServerTimelineEvent,
    _RealtimeSchedule,
)
from .stt import transcripts
from .user import UserSpeech, _check_speeches
from .vad import detections
from .voice import Synthesis

SAMPLE_RATE = 24_000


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
        turn_detection: TurnDetectionSpec | None = None,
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
        self._turn_detection = turn_detection
        self._timeline_changed = asyncio.Event()
        self._speech_segment: dict[int, int] = self._build_speech_segments()
        self._transcribed_segs = {
            seg
            for i, seg in self._speech_segment.items()
            if has_transcript(self._speeches[i].transcript)
        }
        self._latest_started_seg = 0
        self._seg_ended: set[int] = set()
        self._seg_has_final: set[int] = set()
        self._seg_triggered: set[int] = set()
        self.table = StampTable(sample_rate=sample_rate)
        self.activity = Activity()
        self.schedule = _RealtimeSchedule(max((ev.at_us for ev in self.timeline()), default=0))
        if not self._speeches:
            self.schedule.finish()
        self.replies = Replies()
        self._history = RealtimeHistory(ledger)
        self.delivered, self.truncations = self._history.delivered, self._history.truncations
        self._recorded_faults: set[tuple[str, int]] = set()
        self._calls = self._utterances = self._event_seq = self._reconnects = 0
        self._call_ids: set[str] = set()
        self._needs_reconnect = False

    def next_utterance(self) -> int:
        """Allocate the next utterance number shared with supplied audio."""
        self._utterances += 1
        return self._utterances

    def _effective_silence_us(self) -> int:
        td = self._turn_detection
        if td is not None and td.mode == "server_vad" and td.silence_us is not None:
            return td.silence_us
        return self._vad_min_silence_us

    def _build_speech_segments(self) -> dict[int, int]:
        mapping: dict[int, int] = {}
        seg = 0
        start_speech: int | None = None
        for det in detections(
            self._speeches,
            self._vad_min_speech_us,
            self._effective_silence_us(),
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

    def set_turn_detection(self, spec: TurnDetectionSpec | None) -> None:
        self._turn_detection = spec
        self._speech_segment = self._build_speech_segments()
        self._transcribed_segs = {
            seg
            for i, seg in self._speech_segment.items()
            if has_transcript(self._speeches[i].transcript)
        }
        self.schedule.last_us = max((ev.at_us for ev in self.timeline()), default=0)
        self._timeline_changed.set()

    def _trigger_ready(self) -> bool:
        latest = self._latest_started_seg
        if latest == 0 or latest not in self._seg_ended:
            return False
        if any(s not in self._seg_has_final for s in self._transcribed_segs if s <= latest):
            return False
        untriggered = [
            s for s in self._transcribed_segs if s <= latest and s not in self._seg_triggered
        ]
        if untriggered:
            self._seg_triggered.update(untriggered)
            return True
        return False

    def on_vad_start(self, speech: int) -> None:
        """Record a server-VAD segment start so slow earlier transcripts do not speak over it."""
        seg = self._speech_segment.get(speech)
        if seg is not None:
            self._latest_started_seg = max(self._latest_started_seg, seg)

    def on_vad_end(self, speech: int) -> bool:
        """Record a server-VAD segment end; return True when the segment should now respond."""
        seg = self._speech_segment.get(speech)
        if seg is not None:
            self._seg_ended.add(seg)
            self._latest_started_seg = max(self._latest_started_seg, seg)
        return self._trigger_ready()

    def on_final(self, speech: int, text: str) -> bool:
        """Record a final speech transcript; return True when its VAD segment should respond."""
        seg = self._speech_segment.get(speech)
        if seg is not None and text.strip():
            self._seg_has_final.add(seg)
            self._latest_started_seg = max(self._latest_started_seg, seg)
        return self._trigger_ready()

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

    def has_pending_reconnect(self) -> bool:
        return self._needs_reconnect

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
        eff_silence = self._effective_silence_us()
        raw_dets = list(
            detections(
                self._speeches,
                self._vad_min_speech_us,
                eff_silence,
                early_eou=self._early_eou,
                late_eou=self._late_eou,
            )
        )
        td = self._turn_detection
        starts = [d.at_us for d in raw_dets if d.kind == "start"]
        end_idx = 0
        for det in raw_dets:
            at_us = det.at_us
            if det.kind == "end":
                seg_start_us = starts[end_idx] if end_idx < len(starts) else 0
                end_idx += 1
                if td is not None and td.mode == "semantic_vad":
                    sem_us = semantic_vad_wait_us(
                        self._speeches[det.speech].transcript, td.eagerness
                    )
                    at_us += max(0, sem_us - eff_silence)
                if end_idx < len(starts) and at_us >= starts[end_idx]:
                    at_us = max(det.spans[-1][1] + 1, starts[end_idx] - 1)
                at_us = max(seg_start_us + 1, at_us)
            out.append(ServerTimelineEvent(at_us, f"vad_{det.kind}", det.speech, fault=det.fault))
        for tr in transcripts(self._speeches, trailing_interim=self._trailing, revise=self._revise):
            if tr.speech in self._speech_segment and has_transcript(tr.text):
                kind = "final" if tr.final else "interim"
                out.append(
                    ServerTimelineEvent(tr.at_us, kind, tr.speech, text=tr.text, fault=tr.fault)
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
        emitted: set[tuple[str, int, str]] = set()
        try:
            while not stopped():
                pending = [
                    ev for ev in self.timeline() if (ev.kind, ev.speech, ev.text) not in emitted
                ]
                if not pending:
                    return
                ev = pending[0]
                self._timeline_changed.clear()
                sleep_task = asyncio.create_task(sleep_until(origin_us, ev.at_us))
                wake_task = asyncio.create_task(self._timeline_changed.wait())
                try:
                    done, rest = await asyncio.wait(
                        {sleep_task, wake_task}, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in rest:
                        task.cancel()
                    for task in rest:
                        try:
                            await task
                        except asyncio.CancelledError:
                            pass
                    if wake_task in done and sleep_task not in done:
                        continue
                    await sleep_task
                except asyncio.CancelledError:
                    sleep_task.cancel()
                    wake_task.cancel()
                    raise
                if stopped():
                    return
                emitted.add((ev.kind, ev.speech, ev.text))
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

    def commit_assistant_item(self, resp: RealtimeResponse) -> None:
        if resp.word_chunks:
            self._history.commit_assistant_item(resp.item_id, resp.call, resp.text)

    def commit_function_call(self, tc: ToolCall) -> str:
        return self._history.commit_function_call(tc.call_id, tc.name, tc.arguments)

    async def await_tool_calls_due(
        self, t0_us: int, resp: RealtimeResponse, *, stalled: bool = False
    ) -> None:
        """Shared tool-call due-time pacing across OpenAI wire and LiveKit realtime streams."""
        if not stalled and resp.stall_us is not None:
            self.record_fault("llm.stall", resp.call, resp.stall_us)
            await sleep_until(now_us(), resp.stall_us)
        if not resp.incomplete and resp.duration_us > 0:
            await sleep_until(t0_us, resp.duration_us + (resp.stall_us or 0))


__all__ = [
    "SAMPLE_RATE",
    "Claim",
    "RealtimeResponse",
    "ScriptedRealtimeServer",
    "ServerTimelineEvent",
]
