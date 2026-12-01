"""Timed interim and final transcripts for a scripted input."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import TypeVar

from ..timing import sleep_until
from .activity import Schedule
from .user import UserSpeech

L = TypeVar("L")


@dataclass(frozen=True)
class Transcript:
    at_us: int
    speech: int
    final: bool
    text: str
    fault: tuple[str, int, int | None] | None = None


def transcripts(
    speeches: list[UserSpeech],
    *,
    chronological: bool = True,
    trailing_interim: dict[int, int] | None = None,
    revise: dict[int, int] | None = None,
) -> Iterator[Transcript]:
    _ = chronological
    trailing = trailing_interim or {}
    revised = revise or {}
    items: list[tuple[int, int, bool, str, tuple[str, int, int | None] | None]] = []
    for index, speech in enumerate(speeches):
        nth = index + 1
        text = speech.transcript
        words = text.split()
        if words:
            span_us = speech.end_us - speech.start_us
            steps = min(len(words), 4)
            for m in range(1, steps + 1):
                prefix = " ".join(words[: (len(words) * m) // steps])
                interim_text = f"uh {prefix}".strip() if nth in revised else prefix
                at_interim = speech.start_us + (span_us * m) // (steps + 1)
                items.append((at_interim, index, False, interim_text, None))
        if nth in revised:
            delta = revised[nth]
            final_at = speech.end_us + speech.stt_delay_us + delta
            items.append((final_at, index, True, text, ("stt.revise", nth, delta)))
        else:
            final_at = speech.end_us + speech.stt_delay_us
            items.append((final_at, index, True, text, None))
        if text and nth in trailing:
            delta = trailing[nth]
            tail = words[-1] if words else text
            items.append(
                (final_at + delta, index, False, tail, ("stt.trailing_interim", nth, delta))
            )
    ordered = sorted(items, key=lambda row: (row[0], row[1], row[2]))
    for at_us, index, final, text, fault in ordered:
        yield Transcript(at_us, index, final, text, fault)


class Recognition(Schedule):
    def __init__(
        self,
        speeches: list[UserSpeech],
        *,
        chronological: bool = True,
        trailing_interim: dict[int, int] | None = None,
        revise: dict[int, int] | None = None,
    ) -> None:
        super().__init__()
        self.speeches = speeches
        self.chronological = chronological
        self._trailing = dict(trailing_interim or {})
        self._revise = dict(revise or {})

    @property
    def last_us(self) -> int:
        return max(
            (
                s.end_us
                + s.stt_delay_us
                + self._revise.get(i + 1, 0)
                + (self._trailing.get(i + 1, 0) if s.transcript else 0)
                for i, s in enumerate(self.speeches)
            ),
            default=0,
        )

    async def events(self, origin_us: int) -> AsyncIterator[Transcript]:
        for event in transcripts(
            self.speeches,
            chronological=self.chronological,
            trailing_interim=self._trailing,
            revise=self._revise,
        ):
            await sleep_until(origin_us, event.at_us)
            yield event
        self.finish()

    async def deliver(
        self,
        origin_us: int,
        hearers: Callable[[int], list[L]],
        send: Callable[[L, Transcript], Awaitable[None]],
        *,
        on_fault: Callable[[str, int, int | None], None] | None = None,
    ) -> None:
        """Each transcript falls due on the run's clock and goes to every recognizer that
        ``hearers`` says heard its speech end. One that none heard is not delivered."""
        injected: set[tuple[str, int]] = set()
        async for event in self.events(origin_us):
            if event.text:
                speech = self.speeches[event.speech]
                check_at = (
                    event.at_us
                    if (not event.final and event.at_us < speech.end_us)
                    else speech.end_us
                )
                listeners = hearers(origin_us + check_at)
                if listeners and event.fault is not None and on_fault is not None:
                    key = (event.fault[0], event.fault[1])
                    if key not in injected:
                        injected.add(key)
                        on_fault(*event.fault)
                for listener in listeners:
                    await send(listener, event)
