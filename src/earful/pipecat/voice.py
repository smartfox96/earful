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
from ..scripted.parties.voice import Synthesis
from ..scripted.voice import SHORTEST, StampTable
from ..scripted.world import sleep_until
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
        word_timestamps: bool = False,
        drop_word_events: dict[int, int | None] | None = None,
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
        if (SAMPLE_RATE * self._letter_us + 500_000) // 1_000_000 < SHORTEST:
            raise ValueError(f"seconds_per_letter is shorter than {SHORTEST} audio samples")
        self._drop_word_events = dict(drop_word_events or {})
        self._dropped_logged: set[int] = set()
        self._reconnect_delay = dict(reconnect_delay or {})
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
        one.contexts.add(context_id)
        t0, starts, pcm = now_us(), [], bytearray()
        for word in text.split():
            starts.append((word, one.spoken[context_id] / SAMPLE_RATE))
            pcm.extend(one.render(word))
            one.spoken[context_id] += one.word_samples[-1]
        with self.activity.working():
            if first:
                await sleep_until(t0, one.ttfb_us)
            if pcm and one.number in self._drop_word_events:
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
                if self._word_timestamps:
                    kept = [
                        (w, t) for w, t in starts if cutoff_us is not None and to_us(t) < cutoff_us
                    ]
                    if kept:
                        await self.add_word_timestamps(kept, context_id)
            elif pcm and self._word_timestamps:
                await self.add_word_timestamps(starts, context_id)
            if pcm:
                yield TTSAudioRawFrame(bytes(pcm), SAMPLE_RATE, 1, context_id=context_id)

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


__all__ = ["SAMPLE_RATE", "StampedTTS"]
