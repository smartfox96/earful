from __future__ import annotations

from typing import Any

from ..checker import NOT_EXERCISED, Verdict
from .assets import _DEFS
from .lanes import _ConversationLanes
from .model import (
    AXIS_H,
    BAND_H,
    CONTRACT_TITLES,
    LABEL_W,
    OUTCOME_WORDS,
    PAD_L,
    PAD_R,
    _clip,
    _e,
    _Ev,
    _Group,
    _instance,
    _int,
    _json,
    _n,
    _plural,
    _sec,
    _str,
    _w,
)
from .primitives import _badge, _Item, _Lane, _pack, _status_shape, _Sub
from .voice import _VoiceLane


class _Timeline(_ConversationLanes, _VoiceLane):
    def framework(self) -> _Lane:
        lane = _Lane(
            "fw",
            "Framework",
            "The framework's own events, and the harness. They explain a run. "
            "They decide no verdict.",
        )
        by_kind: dict[str, list[_Ev]] = {}
        for ev in self.run.framework:
            by_kind.setdefault(ev.kind, []).append(ev)
        for kind, events in by_kind.items():
            sub = _Sub(_e(_clip(kind[3:] or kind, 24)), 14, hint=kind, single_row=True)
            xs: list[float] = []
            for ev in events:
                assert ev.t is not None
                x = self.x(ev.t)
                if xs and x < xs[-1] + 4:
                    x = xs[-1] + 4  # same instant: side by side, in ledger order
                xs.append(x)
            for at, ev in enumerate(events):
                x = xs[at]
                room = (xs[at + 1] if at + 1 < len(xs) else x + 400) - x - 8
                label = _fw_label(ev.data)
                label = label if label and _w(_clip(label, 40)) <= room else ""
                label = _clip(label, 40)
                sub.items.append(self._tick(ev, x, min(room + 6, 8 + _w(label)), label))
            lane.subs.append(sub)
        if self.run.app_raises:
            errors = _Sub("application errors", 20)
            for ev in self.run.app_raises:
                d = ev.data
                label = (
                    f"{_str(d, 'where')} raised {_str(d, 'error') or 'Error'}: {_str(d, 'message')}"
                )
                errors.items.append(self.flag(ev, _clip(label, 96), "x", "c-fail"))
            lane.subs.append(errors)
        if self.run.config_changes:
            changes = _Sub("config changes", 20)
            for ev in self.run.config_changes:
                label = f"{_str(ev.data, 'what')}: {_json(ev.data.get('session'))}"
                changes.items.append(self.flag(ev, _clip(label, 96), "diamond-o", "c-fw"))
            lane.subs.append(changes)
        if not lane.subs:
            lane.subs.append(_Sub("", 14, empty="no framework event in this ledger"))
        return lane

    def _tick(self, ev: _Ev, x: float, width: float, label: str) -> _Item:
        def draw(y: float) -> str:
            inner = self.hit(ev, x - 2, y + 1, max(width, 6), 12)
            inner += (
                f'<line class="fw-tick" x1="{_n(x)}" x2="{_n(x)}" '
                f'y1="{_n(y + 2)}" y2="{_n(y + 12)}"/>'
            )
            if label:
                inner += self.text(x + 4, y + 11, label, "t t3")
            return self.a(ev, inner)

        return _Item(x - 2, x + width, draw)

    def rest(self, lane: _Lane) -> None:
        """Every event with a time that no lane has drawn, so that none is left out."""
        harness = _Sub("harness", 20)
        other = _Sub("other events", 20)
        for ev in self.run.evs:
            if ev.t is None or ev.i in self.placed:
                continue
            if ev is self.run.hangup:
                continue  # drawn across every lane
            elif ev.kind == "history.final":
                label, sub = "history.final: the chat history, read back", harness
            elif ev.source == "harness":
                label, sub = _clip(ev.kind, 32), harness
            else:
                label, sub = _clip(ev.kind, 32), other
            sub.items.append(self.flag(ev, label, "", "c-fw"))
        lane.subs += [s for s in (harness, other) if s.items]

    def verdicts(self) -> _Lane:
        report = self.report
        lane = _Lane(
            "verdicts",
            "Verdicts",
            "One row per contract. Each mark sits at the latest event its verdict rests on.",
        )
        if report is None:
            lane.subs.append(_Sub("", 20, empty="the contracts were not checked"))
            return lane
        if not report.valid:
            lane.subs.append(
                _Sub("", 20, empty="no verdicts: the run is not valid evidence (see the top)")
            )
            return lane
        for name, result in report.results.items():
            sub = _Sub(
                f'<a href="#c-{_e(name)}"><b>{_e(name)}</b></a> {_badge(result.outcome)}',
                20,
                hint=" ".join(CONTRACT_TITLES.get(name, ("", ""))),
            )
            if result.outcome == NOT_EXERCISED:
                sub.empty = "not exercised: this run has no instance of it"
            for v in result.verdicts:
                group = self.sel.of_verdict[id(v)]
                times = [ev.t for ev in (self.run.evs[s] for s in group.events) if ev.t is not None]
                x = self.x(max(times)) if times else PAD_L
                label = (
                    f"{OUTCOME_WORDS.get(v.outcome, v.outcome)}: {_clip(_instance(v.instance), 40)}"
                )
                if v.flags:
                    label += f" [{_plural(len(v.flags), 'flag')}]"
                sub.items.append(self._verdict_mark(v, group, x, label))
            lane.subs.append(sub)
        return lane

    def _verdict_mark(self, v: Verdict, group: _Group, x: float, label: str) -> _Item:
        width = 20 + _w(label)
        title = f"{v.contract} {OUTCOME_WORDS.get(v.outcome, v.outcome)}: {v.summary}"

        def draw(y: float) -> str:
            return (
                f'<a class="m" href="#{group.anchor}"><title>{_e(title)}</title>'
                f'<rect class="hit {group.anchor}" x="{_n(x - 3)}" y="{_n(y + 1)}" '
                f'width="{_n(width + 5)}" height="18" rx="3"/>'
                f'<line class="pole" x1="{_n(x)}" x2="{_n(x)}" y1="{_n(y + 2)}" y2="{_n(y + 18)}"/>'
                f'<g transform="translate({_n(x + 4)} {_n(y + 4)})">{_status_shape(v.outcome)}</g>'
                f"{self.text(x + 20, y + 14, label)}</a>"
            )

        return _Item(x - 3, x + width + 2, draw)

    def build(self) -> str:
        fw = self.framework()
        lanes = [self.user(), self.model(), self.tools(), self.voice(), fw]
        verdicts = self.verdicts()
        # Draw every lane once, so that what is left over is known before the rows are laid out.
        for lane in lanes:
            for sub in lane.subs:
                for item in sub.items:
                    item.draw(0)
        self.rest(fw)
        lanes.append(verdicts)

        labels: list[str] = []
        body: list[str] = []
        bands: list[tuple[float, str]] = []
        y = AXIS_H
        right = self.x(self.run.base + self.hi_s * 1_000_000)
        for lane in lanes:
            bands.append((y, lane.key))
            labels.append(
                f'<div class="ll lt" style="top:{_n(y)}px" title="{_e(lane.note)}">'
                f"{_e(lane.title)}</div>"
            )
            body.append(self.text(PAD_L, y + 14, lane.note, "t t3 note"))
            y += BAND_H + 3
            for sub in lane.subs:
                rows = [sub.items] if sub.single_row else _pack(sub.items)
                if sub.label:
                    labels.append(
                        f'<div class="ll" style="top:{_n(y + sub.label_dy)}px" '
                        f'title="{_e(sub.hint)}">{sub.label}</div>'
                    )
                if not rows or not sub.items:
                    if sub.empty:
                        body.append(self.text(PAD_L, y + sub.label_dy + 14, sub.empty, "t t3"))
                    y += sub.row_h
                    continue
                for row in rows:
                    for item in row:
                        body.append(item.draw(y))
                        right = max(right, item.x1)
                    y += sub.row_h
            y += 7
        height = y + AXIS_H - 6
        hangup_line, hangup_label, hangup_right = self._hangup(height)
        width = max(right, hangup_right) + PAD_R

        out = [
            (
                f'<svg class="tl-svg" width="{_n(width)}" height="{_n(height)}" '
                f'viewBox="0 0 {_n(width)} {_n(height)}" role="group" '
                f'aria-label="Timeline of the run, in seconds from the user origin">'
            ),
            _DEFS,
        ]
        for top, key in bands:
            out.append(
                f'<rect class="band band-{key}" x="0" y="{_n(top)}" width="{_n(width)}" '
                f'height="{_n(BAND_H)}"/>'
            )
        out.append(self._axis(width, height))
        for index in sorted(self.placed):
            gx = self.placed[index]
            out.append(
                f'<line class="gl {self.sel.classes(index)}" x1="{_n(gx)}" x2="{_n(gx)}" '
                f'y1="{_n(AXIS_H)}" y2="{_n(height - AXIS_H + 6)}"/>'
            )
        out.append(hangup_line)
        out += body
        out.append(hangup_label)
        out.append("</svg>")
        return (
            f'<div class="tl-scroll" tabindex="0"><div class="tl" style="width:'
            f'{_n(LABEL_W + width)}px;--print-zoom:{min(1.0, 1040 / (LABEL_W + width)):.3f}">'
            f'<div class="tl-labels" style="width:{LABEL_W}px;height:{_n(height)}px">'
            f"{''.join(labels)}</div>{''.join(out)}</div></div>"
        )

    def _axis(self, width: float, height: float) -> str:
        out = ['<g class="axis">']
        step = 1
        while step * self.scale < 44:
            step = step * 5 if str(step).startswith("1") else step * 2
        bottom = height - AXIS_H + 6
        labelled = range(-(-self.lo_s // step) * step, self.hi_s + 1, step)
        between = range(self.lo_s, self.hi_s + 1) if step > 1 and self.scale >= 20 else range(0)
        for s in sorted({*labelled, *between}):
            x = self.x(self.run.base + s * 1_000_000)
            major = s % step == 0
            out.append(
                f'<line class="{"grid" if major else "grid-minor"}" x1="{_n(x)}" x2="{_n(x)}" '
                f'y1="{_n(AXIS_H - (6 if major else 3))}" y2="{_n(bottom + (6 if major else 3))}"/>'
            )
            if major:
                label = f"{s} s" if s == 0 or s == labelled[0] else str(s)
                for ty in (AXIS_H - 10, bottom + 17):
                    out.append(self.text(x, ty, label, "t ax", ' text-anchor="middle"'))
            if self.scale >= 80 and s < self.hi_s:
                for tenth in range(1, 10):
                    tx = x + tenth * self.scale / 10
                    long = 5 if tenth == 5 else 2.5
                    out.append(
                        f'<path class="grid-minor" d="M{_n(tx)} {_n(AXIS_H)}v{_n(-long)}'
                        f'M{_n(tx)} {_n(bottom)}v{_n(long)}"/>'
                    )
        out.append("</g>")
        return "".join(out)

    def _hangup(self, height: float) -> tuple[str, str, float]:
        run = self.run
        declared = _int(run.scenario, "hangup_us")
        ev = run.hangup
        bottom = height - AXIS_H + 6
        if ev is not None and ev.t is not None:
            x = self.x(ev.t)
            label = f"user hangs up, {self.at(ev.t)}"
            line = f'<line class="hangup" x1="{_n(x)}" x2="{_n(x)}" y1="3" y2="{_n(bottom)}"/>'
            inner = self.hit(ev, x - 3, 1, _w(label) + 12, 15)
            inner += (
                f'<rect class="hangup-tab" x="{_n(x)}" y="2" width="{_n(_w(label) + 8)}" '
                f'height="13"/>{self.text(x + 4, 12, label, "t hangup-t")}'
            )
            tab = self.a(ev, inner, "Nothing after this instant reached the user")
            return line, tab, x + _w(label) + 8
        if declared is not None and run.origin is not None:
            x = self.x(run.base + declared)
            label = f"hangup declared at {_sec(declared)}, not recorded"
            line = (
                f'<line class="hangup hangup-open" x1="{_n(x)}" x2="{_n(x)}" y1="3" '
                f'y2="{_n(bottom)}"/>'
            )
            return line, self.text(x + 4, 12, label, "t t2"), x + _w(label) + 4
        return "", "", 0.0


def _fw_label(data: dict[str, Any]) -> str:
    if isinstance(data.get("new"), str):
        return str(data["new"])
    if isinstance(data.get("text"), str):
        final = " (final)" if data.get("final") is True else ""
        return f'"{data["text"]}"{final}'
    item = data.get("item")
    if isinstance(item, dict):
        role = item.get("role")
        return str(role if isinstance(role, str) else item.get("type", ""))
    for key in ("reason", "source"):
        if isinstance(data.get(key), str):
            return str(data[key])
    return ""
