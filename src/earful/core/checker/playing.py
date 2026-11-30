"""What the sink did with each thing the agent was scripted to say."""

from __future__ import annotations

from functools import cached_property

from .records import Event, Playout, Segment, Spoken, Utterance


class Playing:
    """The playouts of a ledger, read from its segments and the commands the sink received."""

    segments: dict[int, Segment]
    commands: list[Event]
    end: Event
    hangup: Event | None
    utterances: dict[int, Utterance]

    @property
    def spoken(self) -> list[Spoken]:
        """Everything the agent was scripted to say, which the ledger's reader provides."""
        raise NotImplementedError

    @cached_property
    def stamp_owner(self) -> dict[int, tuple[int, int]]:
        """stamp -> (utterance, word index)."""
        return {
            stamp: (u.utterance, index)
            for u in self.utterances.values()
            for index, stamp in enumerate(u.stamps)
        }

    def asked_to_pause(self, paused: Event, resumed: Event | None) -> bool:
        """Whether the output had been asked to pause at some time during this silence."""
        asked, until = False, resumed["seq"] if resumed else self.end["seq"]
        for e in self.commands:
            if e["seq"] > until:
                break
            if e["kind"] == "sink.pause":
                asked = True
            elif e["kind"] == "sink.resume" and e["seq"] < paused["seq"]:
                asked = False
        return asked

    def runs(self) -> list[tuple[list[tuple[int, int]], Segment]]:
        """Each stretch a segment was under way, as its audible spans. A gap left by an empty
        buffer does not end a stretch; a pause the output was asked for does."""
        until = self.end["t_us"]
        out = []
        for segment in self.segments.values():
            spans = segment.audible(until)
            if not spans:
                continue
            run = [spans[0]]
            for (paused, resumed), span in zip(segment.gaps(), spans[1:]):
                if self.asked_to_pause(paused, resumed):
                    out.append((run, segment))
                    run = []
                run.append(span)
            out.append((run, segment))
        return sorted(out, key=lambda run: run[0][0][0])

    def resumes(self) -> list[Event]:
        """Each time a segment became audible again after a pause the output was asked for."""
        return [
            resumed
            for segment in self.segments.values()
            for paused, resumed in segment.gaps()
            if resumed is not None and self.asked_to_pause(paused, resumed)
        ]

    @cached_property
    def playouts(self) -> dict[str, Playout]:
        out: dict[str, Playout] = {}
        for item in self.spoken:
            playout = Playout(item.key, list(item.parts))
            offset = 0
            for part in item.parts:
                self._account(playout, part, offset)
                offset += len(part.words)
            # With none of it in a finished segment, any segment still open may hold it.
            playout.pending |= (
                bool(item.parts) and not playout.segments and bool(self.open_segments())
            )
            out[item.key] = playout
        return out

    def playout(self, call: int) -> Playout:
        return self.playouts[f"reply {call}"]

    def _account(self, playout: Playout, utterance: Utterance, offset: int) -> None:
        index_of = {stamp: offset + i for i, stamp in enumerate(utterance.stamps)}
        first_stamp = utterance.stamps[0] if utterance.stamps else None
        # What the user heard ends when they leave.
        left = self.hangup["t_us"] if self.hangup else None

        def heard(at: int | None) -> int | None:
            return None if at is None or (left is not None and at >= left) else at

        began: list[int] = []  # each instant a segment began to play audio of it
        for segment in self.segments.values():
            # A started segment names its first utterance even if the run ends before it finishes.
            if (
                segment.started is not None
                and segment.started["data"]["utterance"] == utterance.utterance
            ):
                began.append(segment.started["t_us"])
                playout.pending |= segment.finished is None
            done = segment.finished
            # What a segment played is known only once it has finished.
            if done is None or utterance.utterance not in done["data"]["utterances"]:
                continue
            if segment not in playout.segments:
                playout.segments.append(segment)
            d = done["data"]
            playout.interrupted = playout.interrupted or d["interrupted"]
            for stamp, at in zip(d["words_played"], d["words_completed_us"]):
                if stamp not in index_of:
                    continue
                if left is not None and at > left:
                    playout.outlasted_hangup = True
                    continue
                playout.played += 1
                playout.completed_us[index_of[stamp]] = at
            if d["word_cut"] in index_of:
                playout.cut = 1
            if playout.outlasted_hangup:
                playout.cut = 1  # the word under way when the user left is the one they heard cut
            if segment.started is not None:
                if d["utterances"][0] == utterance.utterance:
                    # First in its segment: it began when the segment did.
                    began.append(segment.started["t_us"])
                elif first_stamp in d["words_played"]:
                    # Not first in its segment: it began when the word before it completed.
                    position = d["words_played"].index(first_stamp)
                    if position > 0:
                        began.append(d["words_completed_us"][position - 1])
                elif d["word_cut"] == first_stamp and d["words_completed_us"]:
                    began.append(d["words_completed_us"][-1])
            if playout.settled is None or done["seq"] > playout.settled["seq"]:
                playout.settled = done
        # One text can play in several segments; it was first audible at the earliest.
        first = heard(min(began, default=None))
        if first is not None and (
            playout.first_audible_us is None or first < playout.first_audible_us
        ):
            playout.first_audible_us = first

    def open_segments(self) -> list[int]:
        seen = {e["data"]["segment"] for e in self.commands if e["data"]["segment"] is not None}
        seen |= set(self.segments)
        return sorted(
            n for n in seen if n not in self.segments or self.segments[n].finished is None
        )

    def word_start_us(self, playout: Playout, index: int) -> int | None:
        """When word ``index`` of a reply started playing, if it completed."""
        if index not in playout.completed_us:
            return None
        if index == 0:
            start = playout.first_audible_us
        else:
            start = playout.completed_us.get(index - 1)
        if start is None:
            return None
        # A pause that began exactly as the previous word completed delays this word's start.
        for segment in playout.segments:
            for paused, resumed in segment.pauses:
                if paused["t_us"] == start and resumed is not None and index > 0:
                    start = resumed["t_us"]
        return start
