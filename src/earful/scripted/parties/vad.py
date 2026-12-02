"""Speech boundaries and inference ticks at their scripted times."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from .user import UserSpeech, vad_segments

VAD_STEP_US = 50_000


@dataclass(frozen=True)
class Detection:
    kind: str
    at_us: int
    segment: int
    speech: int
    spans: list[tuple[int, int]]
    fault: tuple[str, int, int | None] | None = None


def detections(
    speeches: list[UserSpeech],
    confirm_us: int,
    silence_us: int,
    *,
    opened: int | None = None,
    ended: set[int] | None = None,
    ticks: bool = False,
    early_eou: dict[int, int] | None = None,
    late_eou: dict[int, int] | None = None,
) -> Iterator[Detection]:
    early, late = early_eou or {}, late_eou or {}
    for number, segment in enumerate(vad_segments(speeches, silence_us, confirm_us)):
        indexed = [(i, speeches[i].start_us, speeches[i].end_us) for i in segment]
        if opened is not None:
            indexed = [(i, max(start, opened), end) for i, start, end in indexed if end > opened]
            while indexed and indexed[0][2] - indexed[0][1] < confirm_us:
                indexed.pop(0)
        if not indexed or (ended is not None and number in ended):
            continue
        spans = [(start, end) for _, start, end in indexed]
        first_speech, last_speech = indexed[0][0], indexed[-1][0]
        start_us, end_us = spans[0][0], spans[-1][1]
        yield Detection("start", start_us + confirm_us, number, first_speech, spans)
        end_at = end_us + silence_us
        end_fault: tuple[str, int, int | None] | None = None
        nth = last_speech + 1
        if nth in early:
            delta = early[nth]
            end_at = max(start_us + confirm_us + 1, end_at - delta)
            end_fault = ("turn.early_eou", nth, delta)
        elif nth in late:
            delta = late[nth]
            end_at = end_at + delta
            end_fault = ("turn.late_eou", nth, delta)
        if ticks:
            step_us = min(confirm_us, VAD_STEP_US)
            tick = start_us + confirm_us + step_us
            while tick < end_at:
                yield Detection("inference", tick, number, first_speech, spans)
                tick += step_us
        yield Detection("end", end_at, number, last_speech, spans, end_fault)
