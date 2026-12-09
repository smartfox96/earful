from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any

from ..checker.playing import audio_started_heard, word_heard
from ..checker.view import Segment
from .model import (
    _cells,
    _clip,
    _e,
    _Ev,
    _int,
    _list,
    _n,
    _order,
    _Playout,
    _plural,
    _sec,
    _str,
    _w,
)
from .primitives import _glyph, _Item, _Lane, _Sub, _TimelineCanvas


@dataclass
class _SegmentLayout:
    """Where a played segment and its words are drawn, and the line under it."""

    seg: _Playout
    begun: _Ev
    done: _Ev | None
    t1: int
    x0: float
    x1: float
    boxes: list[tuple[float, float, str, str, str]]  # x0, x1, class, word, tip
    summary: str
    ghost: str
    width: float
    interrupted: bool


class _VoiceLane(_TimelineCanvas):
    def voice(self) -> _Lane:
        run = self.run
        lane = _Lane(
            "voice",
            "Voice / sink (playout)",
            "The scripted voice and a simulated sink. Playout is the audio the sink consumed, "
            "sample by sample.",
        )
        synthesis = _Sub(
            "synthesis",
            20,
            empty="nothing was synthesized",
            hint="From the first complete word the voice accepted. The hatched part is the "
            "wait for the first audio.",
        )
        for number in sorted(run.utterances, key=_order):
            synthesis.items.append(self._utterance(number, run.utterances[number]))
        playout = _Sub("playout, word by word", 46, empty="nothing was played", label_dy=11)
        for number in sorted(run.segments, key=_order):
            item = self._segment(run.segments[number])
            if item is not None:
                playout.items.append(item)
        commands = _Sub(
            "sink commands",
            20,
            empty="the sink received no command",
            hint="What the framework told the output to do. Playout above is what the output did.",
        )
        glyphs = {
            "sink.pause": "pause",
            "sink.resume": "play",
            "sink.clear": "x",
            "sink.flush": "flush",
        }
        for ev in run.commands:
            segment = ev.data.get("segment")
            tip = "No segment had audio" if segment is None else f"Segment {_clip(segment, 8)}"
            name = _clip(ev.kind.split(".", 1)[1], 20)
            commands.items.append(self.flag(ev, name, glyphs.get(ev.kind, ""), "c-voice", tip))
        lane.subs = [synthesis, playout, commands]
        return lane

    def _utterance(self, number: Any, ev: _Ev) -> _Item:
        assert ev.t is not None
        d = ev.data
        started, ttfb = _int(d, "started_us"), _int(d, "ttfb_us") or 0
        x_end = self.x(ev.t)
        x0 = self.x(started) if started is not None else x_end
        x_audio = self.x(started + ttfb) if started is not None else x_end
        words = len(_list(d, "stamps")) or len(_str(d, "text").split())
        call = d.get("call")
        part = _int(d, "part") or 0
        if call is not None:
            whose = f"reply of call {_clip(call, 8)}" + (f", part {part}" if part > 0 else "")
        else:
            whose = "text the application spoke"
        label = f"utterance {number}: {whose}, {_plural(words, 'word')}"
        right = max(x_end, x_audio)

        def draw(y: float) -> str:
            inner = self.hit(ev, x0 - 2, y + 1, right - x0 + 10 + _w(label), 18)
            inner += (
                f'<rect class="wait-voice" x="{_n(x0)}" y="{_n(y + 5)}" '
                f'width="{_n(max(x_audio - x0, 0))}" height="10"/>'
                f'<line class="tick-voice" x1="{_n(x_audio)}" x2="{_n(x_audio)}" '
                f'y1="{_n(y + 2)}" y2="{_n(y + 18)}"/>'
            )
            if x_end > x_audio:
                inner += (
                    f'<line class="line-voice" x1="{_n(x_audio)}" x2="{_n(x_end)}" '
                    f'y1="{_n(y + 10)}" y2="{_n(y + 10)}"/>'
                    f'<line class="pole c-voice" x1="{_n(x_end)}" x2="{_n(x_end)}" '
                    f'y1="{_n(y + 5)}" y2="{_n(y + 15)}"/>'
                )
            inner += self.text(right + 7, y + 14, label)
            return self.a(
                ev,
                inner,
                "The tick is the first audio the voice released. "
                "The event is recorded when the utterance is final",
            )

        return _Item(x0 - 2, right + 8 + _w(label), draw)

    def _segment(self, seg: _Playout) -> _Item | None:
        done, begun = seg.finished, seg.started
        if begun is None and done is None:
            return None
        if begun is None:
            assert done is not None
            return self._silent_segment(seg, done)
        assert begun.t is not None
        t0 = begun.t
        t1 = done.t if done is not None and done.t is not None else self.run.t_hi
        d = done.data if done is not None else {}
        word_of, order, owner_of = self._words_of(d)
        boxes, cut_note, played, completed = self._word_boxes(seg, d, word_of, t0, t1)
        unplayed = [
            word_of[s][0]
            for s in order
            if s not in self.run.heard_stamps
            and self.run.last_segment_of_utterance.get(owner_of[s]) == seg.number
        ]
        summary = self._segment_summary(seg, d, done, played, completed, cut_note, unplayed)
        ghost = _clip(" ".join(unplayed), 70) if unplayed else ""
        if unplayed:
            summary += f", {len(unplayed)} not played:"
        x0, x1 = self.x(t0), self.x(max(t1, t0))
        layout = _SegmentLayout(
            seg=seg,
            begun=begun,
            done=done,
            t1=t1,
            x0=x0,
            x1=x1,
            boxes=boxes,
            summary=summary,
            ghost=ghost,
            width=_w(summary) + (_w(ghost) + 6 if ghost else 0),
            interrupted=d.get("interrupted") is True,
        )
        return _Item(x0 - 11, max(x1 + 10, x0 + layout.width), partial(self._draw_segment, layout))

    def _silent_segment(self, seg: _Playout, done: _Ev) -> _Item:
        """A segment cleared before it became audible."""
        assert done.t is not None
        x = self.x(done.t)
        label = f"segment {seg.number} was cleared before it became audible"

        def draw_silent(y: float) -> str:
            inner = self.hit(done, x - 3, y + 11, 18 + _w(label), 20)
            inner += f'<rect class="seg-none" x="{_n(x)}" y="{_n(y + 12)}" width="10" height="18"/>'
            inner += self.text(x + 15, y + 25, label, "t t2")
            return self.a(done, inner)

        return _Item(x - 3, x + 16 + _w(label), draw_silent)

    def _words_of(
        self, d: dict[str, Any]
    ) -> tuple[dict[Any, tuple[str, int, int, int]], list[Any], dict[Any, Any]]:
        """Each stamp of the segment's utterances, as its word, microseconds, samples and
        rate, the stamps in synthesis order, and each stamp's owning utterance."""
        word_of: dict[Any, tuple[str, int, int, int]] = {}
        order: list[Any] = []
        owner_of: dict[Any, Any] = {}
        for number in _list(d, "utterances"):
            source = self.run.utterances.get(number) if isinstance(number, (int, str)) else None
            if source is None:
                continue
            stamps = _list(source.data, "stamps")
            texts = _str(source.data, "text").split()
            samples = _list(source.data, "word_samples")
            rate = _int(source.data, "sample_rate") or 0
            for at, stamp in enumerate(stamps):
                if not isinstance(stamp, int):
                    continue
                count = samples[at] if at < len(samples) and isinstance(samples[at], int) else 0
                length = -(-count * 1_000_000 // rate) if rate > 0 else 0
                word_of[stamp] = (texts[at] if at < len(texts) else "", length, count, rate)
                order.append(stamp)
                owner_of[stamp] = number
        return word_of, order, owner_of

    def _word_boxes(
        self,
        seg: _Playout,
        d: dict[str, Any],
        word_of: dict[Any, tuple[str, int, int, int]],
        t0: int,
        t1: int,
    ) -> tuple[list[tuple[float, float, str, str, str]], str, list[int], list[int]]:
        """A box for each played word and the cut one, placed on the audible time, with the
        note on the cut word and the stamps and completion times of the played words."""
        # The checker's own record of a segment says when it was audible.
        audible = Segment(
            0,
            {"t_us": t0},
            [({"t_us": p.t}, {"t_us": r.t} if r is not None else None) for p, r in seg.pauses],
            {"t_us": t1},
        ).audible(t1)
        audible = [(a, b) for a, b in audible if b >= a]

        def position(t: int) -> int:
            return sum(max(0, min(b, t) - a) for a, b in audible)

        def instant(pos: int) -> int:
            for a, b in audible:
                if pos <= b - a:
                    return a + pos
                pos -= b - a
            return audible[-1][1] if audible else t0

        played = [s for s in _list(d, "words_played") if isinstance(s, int)]
        completed = [c for c in _list(d, "words_completed_us") if isinstance(c, int)]
        left = self.run.hangup.t if self.run.hangup is not None else None
        boxes: list[tuple[float, float, str, str, str]] = []  # x0, x1, class, word, tip
        previous = t0
        for stamp, end in zip(played, completed):
            word, length, _count, _rate = word_of.get(stamp, ("", 0, 0, 0))
            begin = instant(max(position(end) - length, 0)) if length else previous
            begin = min(max(begin, previous, t0), end)
            late = not word_heard(end, left)
            tip = f'"{word}" completed at {self.at(end)}' if word else f"word {stamp} completed"
            if late:
                tip += ", after the user had hung up"
            boxes.append((self.x(begin), self.x(end), "w-late" if late else "w", word, tip))
            previous = end
        cut = d.get("word_cut")
        cut_note = ""
        if isinstance(cut, int):
            word, _length, total, rate = word_of.get(cut, ("", 0, 0, 0))
            samples_played = _int(d, "word_cut_samples") or 0
            part = samples_played * 1_000_000 // rate if rate > 0 else 0
            stop = instant(position(previous) + part) if audible else previous
            stop = max(stop, previous)
            of = f" of {total}" if total else ""
            cut_note = f'cut "{_clip(word, 20)}" ({samples_played}{of} samples)'
            tip = f'"{word}" was cut: {samples_played}{of} of its samples played'
            boxes.append(
                (self.x(previous), max(self.x(stop), self.x(previous) + 3), "w-cut", "", tip)
            )
        return boxes, cut_note, played, completed

    def _segment_summary(
        self,
        seg: _Playout,
        d: dict[str, Any],
        done: _Ev | None,
        played: list[int],
        completed: list[int],
        cut_note: str,
        unplayed: list[str],
    ) -> str:
        """What the segment played, in one line under it."""
        if done is None:
            return f"segment {seg.number} had not finished when the ledger ends"
        pushed, reached = _int(d, "pushed_us"), _int(d, "position_us")
        audio = (
            f"{_sec(reached)} of {_sec(pushed)}"
            if reached is not None and pushed is not None
            else "part"
        )
        if d.get("interrupted") is True:
            summary = f"segment {seg.number} interrupted after {audio} of audio"
        else:
            summary = f"segment {seg.number} played out, {_sec(pushed or 0)} of audio"
        counts = [_plural(len(played), "word") + " played"]
        if cut_note:
            counts.append(cut_note)
        summary += ": " + ", ".join(counts)
        left = self.run.hangup.t if self.run.hangup is not None else None
        if left is not None and (
            (
                seg.started is not None
                and seg.started.t is not None
                and not audio_started_heard(seg.started.t, left)
            )
            or any(not word_heard(c, left) for c in completed)
        ):
            summary += "; words after the hangup reached no one"
        return summary

    def _draw_segment(self, layout: _SegmentLayout, y: float) -> str:
        seg, begun, done, t1 = layout.seg, layout.begun, layout.done, layout.t1
        x0, x1, interrupted = layout.x0, layout.x1, layout.interrupted
        summary, ghost = layout.summary, layout.ghost
        top = y + 12
        out = (
            f'<rect class="seg {"seg-cut" if interrupted or done is None else ""}" '
            f'x="{_n(x0)}" y="{_n(top)}" width="{_n(max(x1 - x0, 2))}" height="18"/>'
        )
        for paused, resumed in seg.pauses:
            assert paused.t is not None
            until = resumed.t if resumed is not None and resumed.t is not None else t1
            px0, px1 = self.x(paused.t), self.x(max(until, paused.t))
            out += (
                f'<rect class="paused" x="{_n(px0)}" y="{_n(top)}" '
                f'width="{_n(px1 - px0)}" height="18"><title>not audible: paused from '
                f"{_e(self.at(paused.t))} to {_e(self.at(until))}</title></rect>"
            )
        for bx0, bx1, cls, word, tip in layout.boxes:
            out += (
                f'<g><title>{_e(tip)}</title><rect class="{cls}" x="{_n(bx0 + 1)}" '
                f'y="{_n(top + 1)}" width="{_n(max(bx1 - bx0 - 1, 1))}" height="16"/>'
            )
            if cls != "w-cut":
                out += (
                    f'<line class="done {cls}-done" x1="{_n(bx1)}" x2="{_n(bx1)}" '
                    f'y1="{_n(top)}" y2="{_n(top + 18)}"/>'
                )
            room = bx1 - bx0 - 2.4
            need = _cells(word) * 6.02
            if word and need <= room * 1.3:
                out += self.text(
                    bx0 + 1.6,
                    top + 12.5,
                    word,
                    "t wt",
                    f' textLength="{_n(min(need, room))}" lengthAdjust="spacingAndGlyphs"',
                )
            out += "</g>"
        out += self.start(begun, x0, y + 11, "c-voice", "The segment became audible")
        for paused, resumed in seg.pauses:
            assert paused.t is not None
            px = self.x(paused.t)
            out += self.a(
                paused,
                self.hit(paused, px - 1, y, 12, 12)
                + f'<g class="c-voice" transform="translate({_n(px + 1)} {_n(y + 1)}) '
                f'scale(.9)">{_glyph("pause", 0, 0)}</g>',
                "The segment stopped being audible",
            )
            if resumed is not None and resumed.t is not None:
                rx = self.x(resumed.t)
                out += self.a(
                    resumed,
                    self.hit(resumed, rx - 11, y, 12, 12)
                    + f'<g class="c-voice" transform="translate({_n(rx - 10)} {_n(y + 1)}) '
                    f'scale(.9)">{_glyph("play", 0, 0)}</g>',
                    "The segment became audible again",
                )
        tail = self.text(x0, y + 42, summary, "t t2")
        if ghost:
            tail += self.text(x0 + _w(summary) + 6, y + 42, ghost, "t ghost")
        if done is None:
            return out + tail
        cap = (
            f'<g class="c-voice">{_glyph("torn", x1, top + 4)}</g>'
            if interrupted
            else f'<rect class="seg-end" x="{_n(x1)}" y="{_n(top)}" width="3" height="18"/>'
        )
        inner = self.hit(done, x1 - 1, top - 1, 10, 20)
        inner += self.hit(done, x0 - 2, y + 31, layout.width + 4, 14)
        return out + self.a(
            done,
            inner + cap + tail,
            "The segment ended. What it played is recorded here",
        )
