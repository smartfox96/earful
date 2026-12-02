"""The scripted user on Pipecat: VAD frames at scripted times and tagged transcriptions."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from typing import Any

from pipecat.frames.frames import (
    Frame,
    InterimTranscriptionFrame,
    StartFrame,
    STTMuteFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import STTService
from pipecat.utils.time import time_now_iso8601

from ..core.ledger import Ledger
from ..core.timebase import to_us
from ..scripted.clock import now_us
from ..scripted.parties.activity import Schedule
from ..scripted.parties.stt import Recognition, Transcript
from ..scripted.parties.vad import detections
from ..scripted.world import UserSpeech, WorldOrigin, sleep_until
from .memory import SPEECH


def _cancel_on_left(task: asyncio.Task[Any], left: asyncio.Event) -> None:
    """Cancel ``task`` immediately when ``left`` is set; cancel the watcher when ``task`` ends."""
    if left.is_set():
        task.cancel()
        return

    async def _watch() -> None:
        await left.wait()
        if not task.done():
            task.cancel()

    watcher = asyncio.create_task(_watch())
    task.add_done_callback(lambda _t: watcher.cancel())


class ScriptedUser(FrameProcessor):
    """The head of the pipeline: tells the framework when the user starts and stops
    speaking, as a VAD would, at the times the scenario scripts."""

    def __init__(
        self,
        ledger: Ledger,
        speeches: list[UserSpeech],
        origin: WorldOrigin,
        left: asyncio.Event,
        *,
        start_secs: float,
        stop_secs: float,
        early_eou: dict[int, int] | None = None,
        late_eou: dict[int, int] | None = None,
    ) -> None:
        super().__init__()
        self._ledger, self._origin, self._left = ledger, origin, left
        self._speeches = sorted(speeches, key=lambda s: s.start)
        self.activity = Schedule()
        self._start_secs, self._stop_secs = start_secs, stop_secs
        self._early_eou = dict(early_eou or {})
        self._late_eou = dict(late_eou or {})
        self._disabled = False

    def disable_local_vad(self) -> None:
        self._disabled = True
        self.activity.finish()

    def set_vad_params(self, *, start_secs: float, stop_secs: float) -> None:
        """Update the VAD start/stop timings before the pipeline starts."""
        self._start_secs = start_secs
        self._stop_secs = stop_secs

    def clear_late_eou(self) -> None:
        self._late_eou.clear()

    def clear_turn_faults(self) -> None:
        self._early_eou.clear()
        self._late_eou.clear()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame) and not self._disabled:
            task = self.create_task(self._script(), "earful-scripted-vad")
            _cancel_on_left(task, self._left)

    async def _script(self) -> None:
        self._origin.mark("pipeline", now_us())
        t0 = self._origin.t0_us
        assert t0 is not None
        confirm_us, silence_us = to_us(self._start_secs), to_us(self._stop_secs)
        try:
            for event in detections(
                self._speeches,
                confirm_us,
                silence_us,
                early_eou=self._early_eou,
                late_eou=self._late_eou,
            ):
                await sleep_until(t0, event.at_us)
                if self._left.is_set():
                    return
                if event.fault is not None:
                    of, nth, us = event.fault
                    self._ledger.append("world", "provider.fault_injected", of=of, nth=nth, us=us)
                self._ledger.append("world", f"user.vad_{event.kind}", speech=event.speech)
                if event.kind == "start":
                    await self.push_frame(
                        VADUserStartedSpeakingFrame(
                            start_secs=self._start_secs, timestamp=time.time()
                        )
                    )
                else:
                    await self.push_frame(
                        VADUserStoppedSpeakingFrame(
                            stop_secs=self._stop_secs, timestamp=time.time()
                        )
                    )
        except asyncio.CancelledError:
            if not self._left.is_set():
                raise
        finally:
            self.activity.finish()


class ScriptedSTT(STTService):
    """Delivers each speech's transcript at its scripted time. Hears no audio."""

    def __init__(
        self,
        ledger: Ledger,
        speeches: list[UserSpeech],
        origin: WorldOrigin,
        left: asyncio.Event,
        *,
        trailing_interim: dict[int, int] | None = None,
        revise: dict[int, int] | None = None,
    ) -> None:
        # The longest the framework should wait for a transcript after the VAD's stop.
        super().__init__(ttfs_p99_latency=0.0, settings=STTSettings(model=None, language=None))
        self._ledger, self._origin, self._left = ledger, origin, left
        self.script = Recognition(
            sorted(speeches, key=lambda s: s.start),
            trailing_interim=trailing_interim,
            revise=revise,
        )
        self._mutes: list[tuple[int, bool]] = []  # when the service was muted or unmuted

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        return
        yield  # an async generator, as the base class asks; this service is given no audio

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            task = self.create_task(self._script(), "earful-scripted-stt")
            _cancel_on_left(task, self._left)
        elif isinstance(frame, STTMuteFrame):
            self._mutes.append((now_us(), frame.mute))

    async def _script(self) -> None:
        self._origin.mark("pipeline", now_us())
        assert self._origin.t0_us is not None
        try:
            await self.script.deliver(
                self._origin.t0_us,
                self._hearers,
                lambda _, event: self._send(event),
                on_fault=self._on_fault,
            )
        except asyncio.CancelledError:
            if not self._left.is_set():
                raise
        finally:
            self.script.finish()

    def _on_fault(self, of: str, nth: int, us: int | None) -> None:
        self._ledger.append("world", "provider.fault_injected", of=of, nth=nth, us=us)

    def _hearers(self, at_us: int) -> list[ScriptedSTT]:
        """The pipeline's one recognizer, unless the user hung up or it was muted at
        ``at_us``: a muted service drops the audio it is given."""
        muted = next((mute for since, mute in reversed(self._mutes) if since <= at_us), False)
        return [] if self._left.is_set() or muted else [self]

    async def _send(self, event: Transcript) -> None:
        if not event.final:
            await self.push_frame(InterimTranscriptionFrame(event.text, "user", time_now_iso8601()))
        else:
            self._ledger.append(
                "world", "user.transcript_final", speech=event.speech, text=event.text
            )
            frame = TranscriptionFrame(event.text, "user", time_now_iso8601(), finalized=True)
            frame.metadata[SPEECH] = event.speech
            await self.push_frame(frame)


__all__ = ["ScriptedSTT", "ScriptedUser"]
