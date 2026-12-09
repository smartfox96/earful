"""Stamped voice synthesis and application-supplied audio tracking for LiveKit."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, NoReturn

from livekit import rtc
from livekit.agents import tts as lk_tts
from livekit.agents import utils

from ..core.ledger import Ledger
from ..core.timebase import to_seconds, to_us
from ..scripted import patches
from ..scripted.model import Replies
from ..scripted.parties.activity import Activity
from ..scripted.parties.voice import TTS_CHUNK_MS, VoicePacer
from ..scripted.parties.voice import Synthesis as _Synthesis
from ..scripted.provider_errors import scripted
from ..scripted.voice import SHORTEST, StampTable, letters
from . import seams
from .memory import Handles, serving, voice_agent
from .seams import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions

SUPPLIED_AUDIO_KEY = "__earful_supplied__"


def _allocate_word_samples(words: list[str], total_samples: int) -> list[int]:
    """Divide ``total_samples`` proportionally across ``words`` by letter count (>= 1 each)."""
    if not words:
        return []
    if total_samples <= len(words):
        return [1] * len(words)
    weights = [letters(w) for w in words]
    total_w = sum(weights)
    out = [max(1, total_samples * w // total_w) for w in weights]
    diff = total_samples - sum(out)
    idx = len(out) - 1
    while diff > 0:
        out[idx] += 1
        diff -= 1
        idx = (idx - 1) % len(out)
    while diff < 0:
        if out[idx] > 1:
            out[idx] -= 1
            diff += 1
        idx = (idx - 1) % len(out)
    return out


@dataclass
class _SuppliedUtterance:
    number: int
    started_us: int
    sample_rate: int
    text_parts: list[str]
    agent: str | None = None
    handle: int | None = None
    total_samples: int = 0
    exhausted: bool = False
    stamps: list[int] = field(default_factory=list)
    word_samples: list[int] = field(default_factory=list)
    finalized: bool = False


class StampedTTS(lk_tts.TTS[NoReturn]):
    """Emits PCM from which the sink reads the stamp of the word each sample belongs to.
    A word's audio lasts ``seconds_per_letter`` for each of its letters."""

    def __init__(
        self,
        ledger: Ledger,
        replies: Replies,
        *,
        handles: Handles | None = None,
        sample_rate: int = 24000,
        seconds_per_letter: float = 0.06,
        ttfb: float = 0.2,
        ttfb_us: dict[int, int] | None = None,
        synthesis_rate: float = 2.0,
        drop_word_events: dict[int, int | None] | None = None,
        burst: frozenset[int] | set[int] | None = None,
        stall: dict[int, int] | None = None,
        reconnect_delay: dict[int, int] | None = None,
        table: StampTable | None = None,
        next_utterance: Callable[[], int] | None = None,
    ) -> None:
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=True),
            sample_rate=sample_rate,
            num_channels=1,
        )
        self._ledger = ledger
        self._replies = replies
        self._handles = handles or Handles()
        self._ttfb_us = to_us(ttfb)
        self._synthesis_rate = synthesis_rate
        # Utterance (from 1) -> a time to first audio the scenario declared for it.
        self._ttfb_by_utterance = dict(ttfb_us or {})
        self._drop_word_events = dict(drop_word_events or {})
        self._burst = frozenset(burst or ())
        self._stall = dict(stall or {})
        self._reconnect_delay = dict(reconnect_delay or {})
        self._needs_reconnect = False
        self._last_utterance_seq = -1
        self._reconnects = 0
        self._letter_us = to_us(seconds_per_letter)
        if (sample_rate * self._letter_us + 500_000) // 1_000_000 < SHORTEST:
            raise ValueError(f"seconds_per_letter is shorter than {SHORTEST} audio samples")
        self._utterances = 0
        self._next_utterance = next_utterance
        self._supplied: dict[int, _SuppliedUtterance] = {}
        self.activity = Activity()
        self.table = table if table is not None else StampTable(sample_rate=sample_rate)

    async def maybe_reconnect(self) -> None:
        cleared = self._last_utterance_seq >= 0 and any(
            e["kind"] == "sink.clear" and e["seq"] > self._last_utterance_seq
            for e in self._ledger.events
        )
        if not (self._needs_reconnect or cleared):
            return
        self._needs_reconnect = False
        self._last_utterance_seq = len(self._ledger.events)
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
            await asyncio.sleep(to_seconds(delay_us))

    def note_interrupted(self) -> None:
        self._needs_reconnect = True

    def _alloc_utterance(self) -> int:
        if self._next_utterance is not None:
            return self._next_utterance()
        self._utterances += 1
        return self._utterances

    def note_pacing_fault(self, utterance: int, of: str, us: int | None) -> None:
        self._ledger.append("world", "provider.fault_injected", of=of, nth=utterance, us=us)

    def pacer_for(self, synthesis: _Synthesis) -> VoicePacer:
        return VoicePacer(
            t0_us=synthesis.t0_us,
            ttfb_us=synthesis.ttfb_us,
            sample_rate=self.sample_rate,
            rate=self._synthesis_rate,
            burst=synthesis.number in self._burst,
            stall_us=self._stall.get(synthesis.number),
        )

    def begin_supplied(
        self, text_parts: list[str], *, agent: str | None = None
    ) -> _SuppliedUtterance:
        number = self._alloc_utterance()
        self._last_utterance_seq = len(self._ledger.events)
        rec = _SuppliedUtterance(
            number=number,
            started_us=self._ledger.now_us(),
            sample_rate=self.sample_rate,
            text_parts=text_parts,
            agent=agent,
        )
        self._supplied[rec.number] = rec
        return rec

    def bind_supplied_handle(self, handle: int, utterance: int) -> None:
        rec = self._supplied.get(utterance)
        if rec is not None:
            rec.handle = handle
        self._replies.application.setdefault(handle, utterance)

    def finalize_supplied(self, utterance: int) -> tuple[list[int], list[int]] | None:
        """Finalize an application-supplied audio utterance idempotently."""
        rec = self._supplied.get(utterance)
        if rec is None:
            return None
        if rec.finalized:
            return rec.stamps, rec.word_samples
        rec.finalized = True
        words = "".join(rec.text_parts).split()
        effective_samples = (
            rec.total_samples
            if rec.exhausted
            else max(
                rec.total_samples,
                sum(
                    (rec.sample_rate * letters(w) * self._letter_us + 500_000) // 1_000_000
                    for w in words
                ),
            )
        )
        word_samples = _allocate_word_samples(words, effective_samples)
        stamps = [
            self.table.add_unencoded(rec.number, idx, word, samples)
            for idx, (word, samples) in enumerate(zip(words, word_samples))
        ]
        rec.stamps = stamps
        rec.word_samples = word_samples
        optional: dict[str, Any] = {"supplied_audio": True}
        if rec.agent is not None:
            optional["agent"] = rec.agent
        self._ledger.append(
            "world",
            "tts.synthesized",
            utterance=rec.number,
            call=None,
            part=0,
            handle=rec.handle,
            text=" ".join(words),
            stamps=stamps,
            word_samples=word_samples,
            sample_rate=rec.sample_rate,
            ttfb_us=0,
            started_us=rec.started_us,
            **optional,
        )
        return rec.stamps, rec.word_samples

    def synthesize(
        self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> Any:
        stream = _StampedChunkedStream(tts=self, input_text=text, conn_options=conn_options)
        stream.served = serving(self._handles, voice=True)
        stream.agent = voice_agent() if stream.served is not None else None
        return stream

    def stream(self, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> Any:
        stream = _StampedSynthesizeStream(tts=self, conn_options=conn_options)
        stream.served = serving(self._handles, voice=True)
        stream.agent = voice_agent() if stream.served is not None else None
        return stream

    def _begin(self, served: tuple[int, int] | None, *, agent: str | None = None) -> _Synthesis:
        """A new utterance, spoken for the reply ``served`` names if a model call gave one."""
        number = self._alloc_utterance()
        self._last_utterance_seq = len(self._ledger.events)
        call = self._replies.serving.get(served) if served is not None else None
        handle = served[0] if served is not None else None
        if call is None and handle is not None:
            self._replies.application.setdefault(handle, number)
        return _Synthesis(
            number,
            self._ledger,
            self.table,
            self.sample_rate,
            self._letter_us,
            self._ttfb_by_utterance.get(number, self._ttfb_us),
            call=call,
            part=self._replies.next_part(call),
            handle=handle,
            agent=agent if call is None else None,
        )


def watch_session_say(session: Any, tts: StampedTTS, handles: Handles) -> None:
    """Wrap ``session.say`` so application-supplied audio frames are tagged without altering PCM."""

    def _make_say(orig_say: Any) -> Any:
        def _say(
            text: str | AsyncIterable[str],
            *args: Any,
            audio: Any = seams.NOT_GIVEN,
            **kwargs: Any,
        ) -> Any:
            if audio is seams.NOT_GIVEN or audio is None:
                return orig_say(text, *args, audio=audio, **kwargs)
            current = seams.current_agent(session)
            agent_label = handles.agent_label(current) if current is not None else None
            text_parts: list[str] = [text] if isinstance(text, str) else []
            handle_box: list[Any] = []
            utt_box: list[int] = []
            text_done = isinstance(text, str)
            audio_done = False

            def _maybe_finalize() -> None:
                if text_done and audio_done and utt_box:
                    tts.finalize_supplied(utt_box[0])

            forwarded_text: str | AsyncIterable[str]
            if isinstance(text, str):
                forwarded_text = text
            else:

                async def _tee_text(src: AsyncIterable[str]) -> AsyncIterator[str]:
                    nonlocal text_done
                    try:
                        async for piece in src:
                            text_parts.append(piece)
                            yield piece
                    finally:
                        text_done = True
                        _maybe_finalize()

                forwarded_text = _tee_text(text)

            async def _tagged_audio(
                src: AsyncIterable[rtc.AudioFrame],
            ) -> AsyncIterator[rtc.AudioFrame]:
                nonlocal audio_done
                rec = tts.begin_supplied(text_parts, agent=agent_label)
                utterance = rec.number
                utt_box.append(utterance)
                if handle_box and handle_box[0] is not None:
                    tts.bind_supplied_handle(handles.number(handle_box[0]), utterance)
                try:
                    async for frame in src:
                        rec.sample_rate = frame.sample_rate
                        rec.total_samples += frame.samples_per_channel
                        tag = (utterance, frame.samples_per_channel)
                        patches.setitem(frame.userdata, SUPPLIED_AUDIO_KEY, tag)
                        yield frame
                    rec.exhausted = True
                finally:
                    audio_done = True
                    _maybe_finalize()

            handle = orig_say(forwarded_text, *args, audio=_tagged_audio(audio), **kwargs)
            handle_box.append(handle)
            return handle

        return _say

    seams.wrap_session_say(session, _make_say)


class _StampedChunkedStream(lk_tts.ChunkedStream):
    served: tuple[int, int] | None = None  # the speech handle and step it is spoken for
    agent: str | None = None  # the agent whose tts_node voices it

    @scripted("voice")
    async def _run(self, output_emitter: Any) -> None:
        tts = seams.voice_of(self)
        assert isinstance(tts, StampedTTS)
        output_emitter.initialize(
            request_id=utils.shortuuid("earful_tts_"),
            sample_rate=tts.sample_rate,
            num_channels=1,
            mime_type="audio/pcm",
            frame_size_ms=TTS_CHUNK_MS,
        )
        with tts.activity.working():
            await tts.maybe_reconnect()
            synthesis = tts._begin(self.served, agent=self.agent)
            pacer = tts.pacer_for(synthesis)
            try:
                pcm = b"".join(synthesis.render(word) for word in seams.input_text(self).split())
                if pcm:
                    async for piece in pacer.chunks(
                        pcm, lambda of, us: tts.note_pacing_fault(synthesis.number, of, us)
                    ):
                        output_emitter.push(piece)
                output_emitter.flush()
            except asyncio.CancelledError:
                tts.note_interrupted()
                raise
            finally:
                synthesis.finish()


class _StampedSynthesizeStream(lk_tts.SynthesizeStream):
    served: tuple[int, int] | None = None  # the speech handle and step it is spoken for
    agent: str | None = None  # the agent whose tts_node voices it

    @scripted("voice")
    async def _run(self, output_emitter: Any) -> None:
        tts = seams.voice_of(self)
        assert isinstance(tts, StampedTTS)
        output_emitter.initialize(
            request_id=utils.shortuuid("earful_tts_"),
            sample_rate=tts.sample_rate,
            num_channels=1,
            mime_type="audio/pcm",
            frame_size_ms=TTS_CHUNK_MS,
            stream=True,
        )
        with tts.activity.working():
            pending = ""
            synthesis: _Synthesis | None = None
            pacer: VoicePacer | None = None

            async def push(words: list[str]) -> None:
                nonlocal synthesis, pacer
                for word in words:
                    first = synthesis is None
                    if synthesis is None:
                        await tts.maybe_reconnect()
                        synthesis = tts._begin(self.served, agent=self.agent)
                        pacer = tts.pacer_for(synthesis)
                        seams.mark_started(self)
                    assert pacer is not None
                    pcm = synthesis.render(word)

                    def _start_segment() -> None:
                        output_emitter.start_segment(segment_id=utils.shortuuid("earful_segment_"))

                    async for piece in pacer.chunks(
                        pcm,
                        partial(tts.note_pacing_fault, synthesis.number),
                        before_first=_start_segment if first else None,
                    ):
                        output_emitter.push(piece)

            try:
                async for data in seams.stream_input(self):
                    if isinstance(data, str):
                        pending += data
                        words = pending.split()
                        pending = words.pop() if words and not pending[-1].isspace() else ""
                        await push(words)
                    else:
                        await push(pending.split())
                        pending = ""
                        if synthesis is not None:
                            synthesis.finish()
                            synthesis = None
                            pacer = None
                            output_emitter.end_segment()
            except asyncio.CancelledError:
                tts.note_interrupted()
                raise
            finally:
                if synthesis is not None:
                    synthesis.finish()


__all__ = ["SUPPLIED_AUDIO_KEY", "StampedTTS", "watch_session_say"]
