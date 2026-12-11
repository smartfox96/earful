"""Stamped voice synthesis service for Pipecat."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field

from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService

from ..core.ledger import Ledger
from ..core.timebase import to_seconds, to_us
from ..scripted.clock import now_us
from ..scripted.model import Replies
from ..scripted.parties.activity import Activity
from ..scripted.parties.voice import Synthesis, VoicePacer
from ..scripted.voice import SHORTEST, StampTable
from . import seams
from .memory import CALL

SAMPLE_RATE = 24000


class StampedTTS(TTSService):
    """The LiveKit adapter's stamped voice, as a Pipecat service: the sink reads from the
    audio the stamp of the word each sample belongs to."""

    def __init__(
        self,
        ledger: Ledger,
        replies: Replies,
        *,
        seconds_per_letter: float,
        ttfb: float,
        ttfb_us: dict[int, int],
        synthesis_rate: float = 2.0,
        word_timestamps: bool = False,
        drop_word_events: dict[int, int | None] | None = None,
        burst: frozenset[int] | set[int] | None = None,
        stall: dict[int, int] | None = None,
        reconnect_delay: dict[int, int] | None = None,
    ) -> None:
        # A voice that says when each word starts lets Pipecat keep, of an interrupted
        # reply, the words whose time had come. One that does not gives it a sentence's
        # text only once the whole sentence has been written out.
        self._word_timestamps = word_timestamps
        super().__init__(
            push_text_frames=not word_timestamps,
            push_start_frame=True,
            push_stop_frames=True,
            sample_rate=SAMPLE_RATE,
            settings=TTSSettings(model=None, voice=None, language=None),
        )
        self._ledger, self._replies = ledger, replies
        self._letter_us, self._ttfb_us, self._ttfb_by_utterance = (
            to_us(seconds_per_letter),
            to_us(ttfb),
            ttfb_us,
        )
        self._synthesis_rate = synthesis_rate
        if (SAMPLE_RATE * self._letter_us + 500_000) // 1_000_000 < SHORTEST:
            raise ValueError(f"seconds_per_letter is shorter than {SHORTEST} audio samples")
        self._drop_word_events = dict(drop_word_events or {})
        self._dropped_logged: set[int] = set()
        self._burst = frozenset(burst or ())
        self._stall = dict(stall or {})
        self._reconnect_delay = dict(reconnect_delay or {})
        self._needs_reconnect = False
        self._reconnects = 0
        self._utterances = 0
        self._reply: str | None = None  # the model reply being generated, if one is
        self._open: dict[str, _Utterance] = {}  # by reply, or by audio context outside one
        self._processing: Frame | None = None
        self._bound: dict[str, int] = {}  # context id -> the model call it speaks
        self._own: dict[str, int] = {}  # context id -> the application's utterance it speaks
        self.activity = Activity()
        self.table = StampTable(sample_rate=SAMPLE_RATE)

    async def on_turn_context_created(self, context_id: str) -> None:
        frame = self._processing
        call = frame.metadata.get(CALL) if isinstance(frame, LLMFullResponseStartFrame) else None
        if isinstance(call, int):
            self._bound[context_id] = call
        await super().on_turn_context_created(context_id)

    @property
    def word_timestamps(self) -> bool:
        return self._word_timestamps

    def give_word_times(self) -> None:
        """Say when each word starts, as the application's voice does."""
        self._word_timestamps = True
        seams.give_word_times(self)

    def set_replies(self, replies: Replies) -> None:
        """Bind reply part tracking to ``replies`` (e.g. a realtime server's replies)."""
        self._replies = replies

    def spoken_for(self, context_id: str | None) -> tuple[int | None, int | None]:
        """The model call, or the direct utterance, a voice context speaks."""
        if context_id is None:
            return None, None
        return self._bound.get(context_id), self._own.get(context_id)

    def is_utterance_open(self, utterance: int) -> bool:
        """Whether ``utterance`` still has an open synthesis context."""
        return any(one.number == utterance for one in self._open.values())

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        # Pipecat hands over one sentence at a time. A reply's sentences are one utterance,
        # as a reply's stream is one in the LiveKit adapter, even where Pipecat ends an
        # audio context between two of them because the model was slow.
        call = self._bound.get(context_id)
        key = f"call {call}" if call is not None else context_id
        one = self._open.get(key)
        first = one is None  # the utterance waits for its first audio once
        if first and self._needs_reconnect:
            self._needs_reconnect = False
            self._reconnects += 1
            delay_us = self._reconnect_delay.get(self._reconnects)
            if delay_us is not None:
                self._ledger.append(
                    "world",
                    "provider.fault_injected",
                    of="tts.reconnect_delay",
                    nth=self._reconnects,
                    us=delay_us,
                )
                with self.activity.working():
                    await asyncio.sleep(to_seconds(delay_us))
        if one is None:
            self._utterances += 1
            if call is None:
                self._own[context_id] = self._utterances
            one = self._open[key] = _Utterance(
                number=self._utterances,
                ledger=self._ledger,
                table=self.table,
                sample_rate=SAMPLE_RATE,
                letter_us=self._letter_us,
                ttfb_us=self._ttfb_by_utterance.get(self._utterances, self._ttfb_us),
                call=call,
                part=self._replies.next_part(call),
                handle=None,
            )
        if first or one.pacer is None:
            one.pacer = VoicePacer(
                t0_us=now_us(),
                ttfb_us=one.ttfb_us,
                sample_rate=SAMPLE_RATE,
                rate=self._synthesis_rate,
                burst=one.number in self._burst,
                stall_us=self._stall.get(one.number),
            )
        one.contexts.add(context_id)
        starts, pcm = [], bytearray()
        for word in text.split():
            starts.append((word, one.spoken[context_id] / SAMPLE_RATE))
            pcm.extend(one.render(word))
            one.spoken[context_id] += one.word_samples[-1]

        async def _emit_timestamps() -> None:
            if not pcm or not self._word_timestamps:
                return
            if one.number in self._drop_word_events:
                cutoff_us = self._drop_word_events[one.number]
                if one.number not in self._dropped_logged:
                    self._dropped_logged.add(one.number)
                    self._ledger.append(
                        "world",
                        "provider.fault_injected",
                        of="tts.drop_word_events",
                        nth=one.number,
                        us=cutoff_us,
                    )
                kept = [(w, t) for w, t in starts if cutoff_us is not None and to_us(t) < cutoff_us]
                if kept:
                    await self.add_word_timestamps(kept, context_id)
            else:
                await self.add_word_timestamps(starts, context_id)

        def _on_pacing_fault(of: str, us: int | None) -> None:
            self._ledger.append("world", "provider.fault_injected", of=of, nth=one.number, us=us)

        with self.activity.working():
            assert one.pacer is not None
            if not first:
                await _emit_timestamps()
            if pcm:
                async for piece in one.pacer.chunks(
                    bytes(pcm),
                    _on_pacing_fault,
                    before_first=_emit_timestamps if first else None,
                ):
                    yield TTSAudioRawFrame(piece, SAMPLE_RATE, 1, context_id=context_id)

    async def push_frame(
        self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM
    ) -> None:
        if isinstance(frame, TTSStoppedFrame) and frame.context_id is not None:
            for key, one in list(self._open.items()):
                one.contexts.discard(frame.context_id)
                if not one.contexts and key != self._reply:
                    self.close(key)  # the reply's last sentence has been synthesized
        await super().push_frame(frame, direction)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, InterruptionFrame):
            had_speech = bool(self._open or self._utterances > 0)
            self.close_all()  # nothing more of these replies will be synthesized
            self._reply = None
            if had_speech:
                self._needs_reconnect = True
        elif isinstance(frame, LLMFullResponseStartFrame):
            call = frame.metadata.get(CALL)
            self._reply = f"call {call}" if isinstance(call, int) else None
        self._processing = frame
        try:
            await super().process_frame(frame, direction)
        finally:
            self._processing = None
        if isinstance(frame, LLMFullResponseEndFrame) and self._reply is not None:
            reply, self._reply = self._reply, None
            if reply in self._open and not self._open[reply].contexts:
                self.close(reply)  # its audio contexts had all ended before the reply did

    def close_all(self) -> None:
        for key in list(self._open):
            self.close(key)

    def close(self, key: str) -> None:
        one = self._open.pop(key, None)
        if one is None:
            return
        one.finish()


@dataclass
class _Utterance(Synthesis):
    contexts: set[str] = field(default_factory=set)  # audio contexts still open
    spoken: Counter[str] = field(default_factory=Counter)  # samples so far, by context
    pacer: VoicePacer | None = None


__all__ = ["SAMPLE_RATE", "StampedTTS"]
