"""What the sink did with each thing the agent was scripted to say."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from .records import Event, Playout, Segment, Spoken, Utterance, plain


def word_heard(at_us: int, hangup_us: int | None) -> bool:
    """Whether a word that completed at ``at_us`` was heard (at or before the hangup)."""
    return hangup_us is None or at_us <= hangup_us


def audio_started_heard(start_us: int, hangup_us: int | None) -> bool:
    """Whether audio that started at ``start_us`` was heard (strictly before the hangup)."""
    return hangup_us is None or start_us < hangup_us


def clip_audible(spans: list[tuple[int, int]], hangup_us: int | None) -> list[tuple[int, int]]:
    """Clip audible intervals at the hangup; intervals starting at or after it were not heard."""
    if hangup_us is None:
        return spans
    return [(a, min(b, hangup_us)) for a, b in spans if a < hangup_us]


@dataclass(frozen=True)
class HeardSegment:
    """What the user heard of one finished playout segment, clipped at the hangup."""

    segment: int
    utterances: tuple[int, ...]
    text_synthesized: str
    text_played: str
    played: int
    played_us: int
    interrupted: bool
    audible: bool
    event: Event


class Playing:
    """The playouts of a ledger, read from its segments and the commands the sink received."""

    segments: dict[int, Segment]
    commands: list[Event]
    end: Event
    hangup: Event | None
    utterances: dict[int, Utterance]

    @property
    def hangup_us(self) -> int | None:
        return self.hangup["t_us"] if self.hangup else None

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
        """Each stretch a segment was under way, as its audible spans clipped at the hangup.
        A gap left by an empty buffer does not end a stretch; a pause the output was asked for
        does."""
        until = self.end["t_us"]
        left = self.hangup_us
        out = []
        for segment in self.segments.values():
            spans = segment.audible(until)
            if not spans:
                continue
            run = [spans[0]]
            for (paused, resumed), span in zip(segment.gaps(), spans[1:]):
                if self.asked_to_pause(paused, resumed):
                    clipped = clip_audible(run, left)
                    if clipped:
                        out.append((clipped, segment))
                    run = []
                run.append(span)
            clipped = clip_audible(run, left)
            if clipped:
                out.append((clipped, segment))
        return sorted(out, key=lambda run: run[0][0][0])

    def resumes(self) -> list[Event]:
        """Each time a segment became audible again after a pause the output was asked for,
        strictly before the hangup."""
        left = self.hangup_us
        return [
            resumed
            for segment in self.segments.values()
            for paused, resumed in segment.gaps()
            if resumed is not None
            and audio_started_heard(resumed["t_us"], left)
            and self.asked_to_pause(paused, resumed)
        ]

    def heard_starts(self) -> list[Event]:
        """Each time a segment started or resumed playing strictly before the hangup."""
        left = self.hangup_us
        starts = [
            s.started
            for s in self.segments.values()
            if s.started is not None and audio_started_heard(s.started["t_us"], left)
        ] + self.resumes()
        starts.sort(key=lambda e: e["seq"])
        return starts

    def heard_segments(self) -> list[HeardSegment]:
        """What the user heard of each finished playout segment, in finish order."""
        left = self.hangup_us
        until = self.end["t_us"]
        stamp_word: dict[int, str] = {
            stamp: word for u in self.utterances.values() for stamp, word in zip(u.stamps, u.words)
        }
        seen_stamps: set[int] = set()
        finished = sorted(
            (s for s in self.segments.values() if s.finished is not None),
            key=lambda s: s.finished["seq"] if s.finished is not None else 0,
        )
        out: list[HeardSegment] = []
        for segment in finished:
            done = segment.finished
            assert done is not None
            d = done["data"]
            utts = tuple(d.get("utterances", ()))
            synth_text = " ".join(
                " ".join(self.utterances[u].words) for u in utts if u in self.utterances
            )
            audible = bool(d.get("audible")) and (
                segment.started is None or audio_started_heard(segment.started["t_us"], left)
            )
            heard_words: list[str] = []
            heard_count = 0
            words_played = d.get("words_played", ())
            completed = d.get("words_completed_us", ())
            if words_played:
                for stamp, at in zip(words_played, completed):
                    if not word_heard(at, left) or stamp in seen_stamps:
                        continue
                    seen_stamps.add(stamp)
                    heard_count += 1
                    word = stamp_word.get(stamp, "")
                    if word:
                        heard_words.append(word)
                text_played = " ".join(heard_words)
            elif audible and d.get("text_played") and word_heard(done["t_us"], left):
                text_played = plain(d["text_played"])
            else:
                text_played = ""
            pos_us = int(d.get("position_us", 0))
            if not audible:
                played_us = 0
            elif left is None or done["t_us"] <= left:
                played_us = pos_us
            else:
                clipped = clip_audible(segment.audible(until), left)
                played_us = min(pos_us, sum(max(0, b - a) for a, b in clipped))
            out.append(
                HeardSegment(
                    segment=segment.number,
                    utterances=utts,
                    text_synthesized=synth_text,
                    text_played=text_played,
                    played=heard_count,
                    played_us=played_us,
                    interrupted=bool(d.get("interrupted")),
                    audible=audible,
                    event=done,
                )
            )
        return out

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
        left = self.hangup_us

        def heard(at: int | None) -> int | None:
            return at if at is not None and audio_started_heard(at, left) else None

        began: list[int] = []  # each instant a segment began to play audio of it
        cut_stamps: set[int] = set()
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
                if not word_heard(at, left):
                    playout.outlasted_hangup = True
                    continue
                word_idx = index_of[stamp]
                if word_idx in playout.completed_us:
                    continue
                cut_stamps.discard(stamp)
                playout.played += 1
                playout.completed_us[word_idx] = at
                playout.word_segment[word_idx] = segment
            if d["word_cut"] in index_of and index_of[d["word_cut"]] not in playout.completed_us:
                cut_stamps.add(d["word_cut"])
            if playout.outlasted_hangup:
                playout.cut = 1  # the word under way when the user left is the one they heard cut
            if segment.started is not None:
                if d["utterances"][0] == utterance.utterance:
                    # First in its segment: it began when the segment did.
                    began.append(segment.started["t_us"])
                elif first_stamp in d["words_played"]:
                    # Not first in its segment: it began when the word before it completed,
                    # or when the segment started if earlier utterances had zero words.
                    position = d["words_played"].index(first_stamp)
                    if position > 0:
                        began.append(d["words_completed_us"][position - 1])
                    else:
                        began.append(segment.started["t_us"])
                elif d["word_cut"] == first_stamp:
                    if d["words_completed_us"]:
                        began.append(d["words_completed_us"][-1])
                    else:
                        began.append(segment.started["t_us"])
            if playout.settled is None or done["seq"] > playout.settled["seq"]:
                playout.settled = done
        if cut_stamps:
            playout.cut = 1
        # One text can play in several segments; it was first audible at the earliest.
        earliest = min(began, default=None)
        if earliest is not None and (
            playout.first_started_us is None or earliest < playout.first_started_us
        ):
            playout.first_started_us = earliest
        first = heard(earliest)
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
        # A pause that began exactly as the previous word completed (or at word 0 start)
        # delays this word's start, provided the word did not finish before the pause ended.
        completed_at = playout.completed_us[index]
        for segment in playout.segments:
            for paused, resumed in segment.pauses:
                if (
                    paused["t_us"] == start
                    and resumed is not None
                    and resumed["t_us"] <= completed_at
                ):
                    start = resumed["t_us"]
        seg = playout.word_segment.get(index)
        if seg is not None and seg.started is not None:
            start = max(start, seg.started["t_us"])
        return start

    def segment_played_us_for(self, seg: HeardSegment, utt_nums: set[int]) -> int:
        """Played audio microseconds in ``seg`` attributable to utterances in ``utt_nums``."""
        if not seg.audible or seg.played_us <= 0:
            return 0
        if set(seg.utterances) <= utt_nums:
            return seg.played_us
        d = seg.event["data"]
        words_played = d.get("words_played", ())
        completed = d.get("words_completed_us", ())
        left = self.hangup_us
        target_by_rate: dict[int, int] = {}
        all_by_rate: dict[int, int] = {}
        seen: set[int] = set()
        first_unheard: int | None = None
        for stamp, at in zip(words_played, completed):
            if stamp in seen:
                continue
            seen.add(stamp)
            if not word_heard(at, left):
                if first_unheard is None:
                    first_unheard = stamp
                continue
            owner = self.stamp_owner.get(stamp)
            if owner is None:
                continue
            u_num, word_idx = owner
            utt = self.utterances.get(u_num)
            if utt is None:
                continue
            ud = utt.event["data"]
            samples_list = ud["word_samples"]
            if word_idx >= len(samples_list):
                continue
            rate = int(ud["sample_rate"])
            n_samples = int(samples_list[word_idx])
            all_by_rate[rate] = all_by_rate.get(rate, 0) + n_samples
            if u_num in utt_nums:
                target_by_rate[rate] = target_by_rate.get(rate, 0) + n_samples

        def _to_us(by_rate: dict[int, int]) -> int:
            return sum(-(-samples * 1_000_000 // rate) for rate, samples in by_rate.items())

        all_complete_us = _to_us(all_by_rate)
        target_us = _to_us(target_by_rate)
        rem_us = max(0, seg.played_us - all_complete_us)
        partial_stamp = first_unheard if first_unheard is not None else d.get("word_cut")
        if partial_stamp is not None and rem_us > 0:
            partial_owner = self.stamp_owner.get(partial_stamp)
            if partial_owner is not None and partial_owner[0] in utt_nums:
                target_us += rem_us
        return min(seg.played_us, target_us)
