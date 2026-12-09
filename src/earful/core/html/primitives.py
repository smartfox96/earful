from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..checker import FAIL, NOT_EXERCISED, PASS, UNOBSERVABLE, Report
from .model import (
    MAX_WIDTH,
    OUTCOME_WORDS,
    PAD_L,
    PX_PER_S,
    _e,
    _Ev,
    _int,
    _n,
    _Pair,
    _Run,
    _sec,
    _Selections,
    _w,
)


@dataclass
class _Item:
    x0: float
    x1: float
    draw: Callable[[float], str]


@dataclass
class _Sub:
    label: str  # HTML
    row_h: float
    items: list[_Item] = field(default_factory=list)
    hint: str = ""
    single_row: bool = False  # never wraps: its items were laid out not to collide
    empty: str = ""
    label_dy: float = 0  # how far below the top of its first row the name sits


@dataclass
class _Lane:
    key: str
    title: str
    note: str
    subs: list[_Sub] = field(default_factory=list)


def _pack(items: list[_Item], gap: float = 10.0) -> list[list[_Item]]:
    rows: list[list[_Item]] = []
    ends: list[float] = []
    for item in sorted(items, key=lambda it: it.x0):
        for at, end in enumerate(ends):
            if item.x0 >= end + gap:
                rows[at].append(item)
                ends[at] = item.x1
                break
        else:
            rows.append([item])
            ends.append(item.x1)
    return rows


def _status_shape(outcome: str) -> str:
    if outcome == PASS:
        return (
            '<circle class="st-pass" cx="6" cy="6" r="6"/>'
            '<path class="st-on" d="M3.2 6.3l2 2L8.9 4.2"/>'
        )
    if outcome == FAIL:
        return (
            '<rect class="st-fail" width="12" height="12" rx="2"/>'
            '<path class="st-on" d="M3.6 3.6l4.8 4.8M8.4 3.6l-4.8 4.8"/>'
        )
    if outcome == UNOBSERVABLE:
        return (
            '<circle class="st-unob" cx="6" cy="6" r="5.2"/>'
            '<path class="st-unob-in" '
            'd="M4.4 4.6a1.7 1.7 0 1 1 2.5 1.5c-.6.4-.9.7-.9 1.4M6 9.3v.4"/>'
        )
    if outcome == NOT_EXERCISED:
        return (
            '<circle class="st-none" cx="6" cy="6" r="5.2"/><path class="st-none" d="M3.6 6h4.8"/>'
        )
    return (
        '<path class="st-inv" d="M6 1.2L11.4 10.8H.6Z"/><path class="st-inv" d="M6 4.6v3M6 9v.3"/>'
    )


def _badge(outcome: str, text: str | None = None) -> str:
    word = OUTCOME_WORDS.get(outcome, outcome) if text is None else text
    return (
        f'<span class="badge b-{_e(outcome if outcome in OUTCOME_WORDS else "other")}">'
        f'<svg class="sg" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">'
        f"{_status_shape(outcome)}</svg>{_e(word)}</span>"
    )


def _glyph(name: str, x: float, y: float) -> str:
    g = f'<g transform="translate({_n(x)} {_n(y)})">'
    shapes = {
        "play": '<path class="gf" d="M1 0l8 5l-8 5z"/>',
        "pause": '<path class="gf" d="M1 0h3v10h-3zM6 0h3v10h-3z"/>',
        "x": '<path class="gs" d="M1.5 1.5l7 7M8.5 1.5l-7 7"/>',
        "flush": '<path class="gs" d="M0 5h6M3.5 2.5L6 5L3.5 7.5M8.5 0v10"/>',
        "stop": '<rect class="gf" x="1" y="1" width="8" height="8"/>',
        "open": '<rect class="gs" x="1.5" y="1.5" width="7" height="7"/>',
        "rise": '<path class="gs" d="M0 9h3.5v-8H9"/>',
        "fall": '<path class="gs" d="M0 1h3.5v8H9"/>',
        "dot": '<circle class="gf" cx="5" cy="5" r="3.6"/>',
        "clock": (
            '<circle class="gs" cx="5" cy="5" r="4.2"/><path class="gs" d="M5 2.6V5l1.8 1.2"/>'
        ),
        "diamond": '<path class="gf" d="M5 0l5 5l-5 5l-5-5z"/>',
        "diamond-o": '<path class="gs" d="M5 .8l4.2 4.2l-4.2 4.2L.8 5z"/>',
        "torn": '<path class="gs" d="M1 -4l4 3.5l-4 3.5l4 3.5l-4 3.5l4 3.5"/>',
    }
    return g + shapes[name] + "</g>"


class _TimelineCanvas:
    def __init__(
        self,
        run: _Run,
        report: Report | None,
        selections: _Selections,
        manifest: dict[str, Any] | None,
        is_minimal: bool,
    ) -> None:
        self.run = run
        self.report = report
        self.sel = selections
        self.manifest = manifest
        self.is_minimal = is_minimal
        self.placed: dict[int, float] = {}  # event index -> its x
        base = run.base
        lo_s = (run.t_lo - base) // 1_000_000
        # An implied end time widens the axis by at most a minute past the events.
        implied = [base + s["end_us"] for s in run.speeches] if run.origin is not None else []
        for pair in run.calls.values():
            answer = pair.outcome
            if answer is not None and answer.t is not None:
                implied.append(answer.t + (_int(answer.data, "duration_us") or 0))
        latest = max([run.t_hi, *(t for t in implied if t <= run.t_hi + 60_000_000)])
        hi_s = max(-(-(latest - base) // 1_000_000), lo_s + 1)
        self.lo_s, self.hi_s = lo_s, hi_s
        span = hi_s - lo_s
        self.scale = PX_PER_S if span * PX_PER_S <= MAX_WIDTH else MAX_WIDTH / span

    def x(self, t: int) -> float:
        """Where a time is drawn. A time outside the axis is drawn at its nearer end."""
        lo, hi = self.lo_s * 1_000_000, self.hi_s * 1_000_000
        return PAD_L + (min(max(t - self.run.base, lo), hi) - lo) * self.scale / 1_000_000

    def at(self, t: int | None) -> str:
        return "no time" if t is None else _sec(t - self.run.base)

    def a(self, ev: _Ev, inner: str, tip: str = "") -> str:
        """``inner`` as the mark of ``ev``: a link that highlights the event."""
        if ev.t is not None:
            self.placed.setdefault(ev.i, self.x(ev.t))
        title = f"{ev.kind}, seq {ev.seq}, at {self.at(ev.t)}" + (f". {tip}" if tip else "")
        return f'<a class="m" href="#t{ev.i}" data-i="{ev.i}"><title>{_e(title)}</title>{inner}</a>'

    def hit(self, ev: _Ev, x: float, y: float, w: float, h: float) -> str:
        return (
            f'<rect class="hit {self.sel.classes(ev.i)}" x="{_n(x)}" y="{_n(y)}" '
            f'width="{_n(max(w, 6))}" height="{_n(h)}" rx="3"/>'
        )

    @staticmethod
    def text(x: float, y: float, value: str, cls: str = "t", extra: str = "") -> str:
        return f'<text class="{cls}" x="{_n(x)}" y="{_n(y)}"{extra}>{_e(value)}</text>'

    def flag(self, ev: _Ev, label: str, glyph: str = "", cls: str = "", tip: str = "") -> _Item:
        assert ev.t is not None
        x = self.x(ev.t)
        gw = 13.0 if glyph else 0.0
        width = 5 + gw + _w(label) + 3

        def draw(y: float) -> str:
            inner = self.hit(ev, x - 3, y + 1, width + 3, 18)
            inner += (
                f'<line class="pole {cls}" x1="{_n(x)}" x2="{_n(x)}" '
                f'y1="{_n(y + 2)}" y2="{_n(y + 18)}"/>'
            )
            if glyph:
                inner += f'<g class="{cls}">{_glyph(glyph, x + 5, y + 5)}</g>'
            inner += self.text(x + 5 + gw, y + 14, label)
            return self.a(ev, inner, tip)

        return _Item(x - 3, x + width, draw)

    def start(self, ev: _Ev, x: float, y: float, cls: str, tip: str = "") -> str:
        return self.a(
            ev,
            self.hit(ev, x - 11, y + 1, 11, 18)
            + f'<path class="arrow {cls}" d="M{_n(x - 8)} {_n(y + 4)}L{_n(x)} {_n(y + 10)}'
            f'L{_n(x - 8)} {_n(y + 16)}Z"/>',
            tip,
        )

    def _interval(
        self, pair: _Pair, glyph: str, line1: str, line2: str, kind: str, solid: bool
    ) -> _Item:
        begun, done = pair.start, pair.outcome
        assert begun is not None and begun.t is not None
        x0 = self.x(begun.t)
        x1 = self.x(done.t) if done is not None and done.t is not None else self.x(self.run.t_hi)
        x1 = max(x1, x0)

        def draw(y: float) -> str:
            out = (
                f'<rect class="bar-{kind}-open{f" bar-{kind}" if solid else ""}" '
                f'x="{_n(x0)}" y="{_n(y + 6)}" width="{_n(x1 - x0)}" height="8"/>'
            )
            out += self.start(begun, x0, y, f"c-{kind}")
            out += self.a(
                begun,
                self.hit(begun, x1 + 15, y + 2, _w(line1) + 4, 14)
                + self.text(x1 + 17, y + 13, line1),
            )
            second = self.text(x1 + 17, y + 26, line2, "t t2")
            if done is None:
                return out + second
            inner = self.hit(done, x1, y + 1, 14, 18)
            inner += self.hit(done, x1 + 15, y + 16, _w(line2) + 4, 14)
            inner += f'<g class="c-{kind}">{_glyph(glyph, x1 + 2, y + 5)}</g>' + second
            return out + self.a(done, inner)

        return _Item(x0 - 11, x1 + 19 + max(_w(line1), _w(line2)), draw)


def _lower(draw: Callable[[float], str], by: float) -> Callable[[float], str]:
    return lambda y: draw(y + by)


def _legend_marks() -> list[tuple[str, str]]:
    def swatch(inner: str, width: int = 34) -> str:
        return (
            f'<svg class="tl-svg lg" width="{width}" height="20" viewBox="0 0 {width} 20" '
            f'aria-hidden="true">{inner}</svg>'
        )

    return [
        (swatch('<rect class="speech" x="2" y="5" width="30" height="10" rx="2"/>'),
         "user speech, true start to true end"),
        (swatch('<path class="arrow c-model" d="M2 4l8 6l-8 6z"/><rect class="wait-model" x="10" '
                'y="4" width="10" height="12"/><rect class="gen" x="20" y="4" width="12" '
                'height="12" rx="2"/>'),
         "model call: request, wait for the first token, generation"),
        (swatch('<rect class="bar-tool-open bar-tool" x="2" y="6" width="18" height="8"/>'
                f'<g class="c-tool">{_glyph("stop", 22, 5)}</g>'),
         "tool call that returned"),
        (swatch('<rect class="bar-tool-open bar-tool" x="2" y="6" width="18" height="8"/>'
                f'<g class="c-tool">{_glyph("x", 22, 5)}</g>'),
         "tool call that raised"),
        (swatch('<rect class="bar-tool-open" x="2" y="6" width="18" height="8"/>'
                f'<g class="c-tool">{_glyph("open", 22, 5)}</g>'),
         "tool call that was cancelled"),
        (swatch('<rect class="bar-tool-open" x="2" y="6" width="18" height="8"/>'),
         "tool call with no outcome"),
        (swatch('<rect class="bar-write-open bar-write" x="2" y="6" width="18" height="8"/>'
                f'<g class="c-write">{_glyph("diamond", 22, 5)}</g>'),
         "write that committed"),
        (swatch(f'<g class="c-write">{_glyph("diamond-o", 4, 5)}{_glyph("x", 20, 5)}</g>'),
         "write deduplicated; write failed"),
        (swatch(f'<line class="pole c-tool" x1="6" x2="6" y1="2" y2="18"/>'
                f'<g class="c-tool">{_glyph("clock", 11, 5)}</g>'),
         "the caller of a write stopped waiting"),
        (swatch('<rect class="wait-voice" x="2" y="5" width="22" height="10"/>'
                '<line class="tick-voice" x1="24" x2="24" y1="2" y2="18"/>'),
         "synthesis: wait for the first audio, then its release"),
        (swatch('<rect class="w" x="2" y="2" width="29" height="16"/>'
                '<line class="done w-done" x1="32" x2="32" y1="1" y2="19"/>'),
         "word played; its right edge is when it completed"),
        (swatch('<rect class="w-cut" x="2" y="2" width="14" height="16"/>'
                f'<g class="c-voice">{_glyph("torn", 20, 5)}</g>'),
         "cut word; end of an interrupted segment"),
        (swatch('<rect class="paused" x="2" y="2" width="30" height="16"/>'),
         "segment paused: not audible"),
        (swatch('<text class="t ghost" x="2" y="14">word</text>'),
         "synthesized, never played"),
        (swatch('<line class="hangup" x1="8" x2="8" y1="1" y2="19"/>'),
         "the user hangs up"),
        (swatch(f'<g transform="translate(2 4)">{_status_shape(PASS)}</g>'
                f'<g transform="translate(18 4)">{_status_shape(FAIL)}</g>'),
         "verdict: pass; fail"),
        (swatch(f'<g transform="translate(2 4)">{_status_shape(UNOBSERVABLE)}</g>'
                f'<g transform="translate(18 4)">{_status_shape(NOT_EXERCISED)}</g>'),
         "unobservable; not exercised"),
    ]  # fmt: skip
