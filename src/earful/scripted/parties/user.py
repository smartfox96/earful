"""The scripted user: when they speak and what the recognizer hears."""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from ...core.timebase import seconds, to_us
from ...core.unicode import has_transcript


@dataclass(frozen=True)
class Turn:
    """One user turn placed relative to the agent's preceding activity or speech."""

    transcript: str
    gap: float = 0.8
    duration: float | None = None
    barge_in: float | None = None
    stt_delay: float = 0.2
    expects_reply: bool | None = None
    backchannel: bool = False
    retires: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.check()

    def check(self) -> None:
        check_transcript(self)
        seconds("gap", self.gap)
        seconds("stt_delay", self.stt_delay)
        if self.duration is not None and seconds("duration", self.duration) == 0:
            raise ValueError("turn duration must be positive")
        if self.barge_in is not None:
            seconds("barge_in", self.barge_in)

    @property
    def resolved_duration(self) -> float:
        if self.duration is not None:
            return float(self.duration)
        return max(0.8, round(max(1, len(self.transcript.split())) * 0.35, 2))


@dataclass(frozen=True)
class UserSpeech:
    """One scripted user utterance, in seconds from the world's origin (first audio frame)."""

    start: float
    end: float
    transcript: str  # empty: VAD fires but STT stays silent (noise)
    stt_delay: float = 0.2
    expects_reply: bool | None = None  # None: true for a non-empty, non-backchannel turn
    backchannel: bool = False  # acknowledging, not taking the floor
    retires: tuple[str, ...] = ()  # intents this turn corrects or cancels

    @classmethod
    def after_reply(
        cls,
        transcript: str,
        *,
        gap: float = 0.8,
        duration: float | None = None,
        barge_in: float | None = None,
        stt_delay: float = 0.2,
        expects_reply: bool | None = None,
        backchannel: bool = False,
        retires: tuple[str, ...] = (),
    ) -> Turn:
        """Place this speech after the previous reply, or during its playout."""
        return Turn(
            transcript, gap, duration, barge_in, stt_delay, expects_reply, backchannel, retires
        )

    @property
    def start_us(self) -> int:
        return to_us(self.start)

    @property
    def end_us(self) -> int:
        return to_us(self.end)

    @property
    def stt_delay_us(self) -> int:
        return to_us(self.stt_delay)

    @property
    def owes_reply(self) -> bool:
        if self.expects_reply is not None:
            return self.expects_reply
        return has_transcript(self.transcript) and not self.backchannel


def check_transcript(speech: Turn | UserSpeech) -> None:
    if not isinstance(speech.transcript, str):
        raise ValueError("speech transcript must be a string")  # noqa: TRY004
    if speech.expects_reply and not has_transcript(speech.transcript):
        raise ValueError("expects_reply requires a speech with a transcript")
    if not isinstance(speech.retires, (list, tuple)) or not all(
        isinstance(name, str) for name in speech.retires
    ):
        raise ValueError("retires must be a sequence of intent names")


def _check_speeches(speeches: list[UserSpeech]) -> list[UserSpeech]:
    speeches = sorted(speeches, key=lambda s: s.start)
    for prev, nxt in itertools.pairwise(speeches):
        if prev.end > nxt.start:
            raise ValueError("scripted user speeches overlap")
    return speeches


def vad_segments(
    speeches: list[UserSpeech], min_silence_us: int, min_speech_us: int = 0
) -> list[list[int]]:
    """The indices of ``speeches``, grouped into what a VAD hears as one segment: a new
    segment opens only on a speech at least ``min_speech_us`` long, and speech that resumes
    within ``min_silence_us`` belongs to the open segment."""
    segments: list[list[int]] = []
    for index, speech in enumerate(speeches):
        if segments and speech.start_us - speeches[segments[-1][-1]].end_us < min_silence_us:
            segments[-1].append(index)
        elif speech.end_us - speech.start_us >= min_speech_us:
            segments.append([index])
    return segments
