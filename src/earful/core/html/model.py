from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from typing import Any

from ..checker import FAIL, NOT_EXERCISED, PASS, UNOBSERVABLE, Report
from ..checker.contracts import DECLARED
from ..checker.labels import contract_title, label_of
from .widths import display_cells

Event = dict[str, Any]

PX_PER_S = 120.0  # at this scale a word of the scripted voice is wide enough for its text
MAX_WIDTH = 9600.0  # a longer run is drawn at a smaller scale
LABEL_W = 172
PAD_L, PAD_R = 18.0, 28.0
AXIS_H = 26.0
BAND_H = 20.0
CH = 6.1  # width reserved for one character of the 10px monospace labels
ELLIPSIS = "…"

CONTRACT_TITLES = {name: (c.title, c.statement) for name, c in DECLARED.items()}

CONTRACT_TITLES["expect"] = (
    contract_title("expect"),
    "Scenario-specific temporal expectations declared with earful.expect.",
)

FLAGS = {
    "late_commit": (
        "A write that was already in flight when the user retired its intent committed afterwards."
    ),
    "judged_on_final_history": (
        "No model call followed the playout, so the final chat history is the judged record."
    ),
    "never_reached_the_output": (
        "No audio of it reached the sink, so it is judged from the moment it came to be."
    ),
    "stopped_as_it_ended": (
        "Every word played and a stop reached the sink as the audio ended. "
        "Either interrupted mark is accepted."
    ),
    "played_on_after_the_hangup": "The sink consumed audio of it after the user had left.",
    "reference_in_doubt": (
        "A pause or clear reached the sink later than the bound. It stays a failure until "
        "the computed interruption point is confirmed against the framework's threshold."
    ),
    "silenced_by_a_tool": "The turn got no spoken reply because its tools asked for none.",
}

OUTCOME_WORDS = {
    PASS: "pass",
    FAIL: "fail",
    UNOBSERVABLE: "unobservable",
    NOT_EXERCISED: "not exercised",
    "invalid": "invalid",
    "unchecked": "not checked",
}


def _e(value: Any) -> str:
    """``value`` as text safe in HTML content and quoted attributes; all ledger text passes here."""
    text = value if isinstance(value, str) else str(value)
    text = text.encode("utf-8", "replace").decode("utf-8")  # a lone surrogate cannot be written
    text = "".join(ch if ch >= " " or ch in "\n\t" else "�" for ch in text)
    return html.escape(text, quote=True)


def _one_line(value: Any) -> str:
    return " ".join(str(value).split())


def _cells(text: str) -> int:
    return display_cells(text)


def _w(text: str) -> float:
    return _cells(text) * CH


def _clip(value: Any, cells: int) -> str:
    raw = value if isinstance(value, str) else str(value)
    cap = max(cells * 8, 512)
    trimmed = raw.lstrip() if len(raw) > cap else raw
    truncated_raw = len(trimmed) > cap
    text = _one_line(trimmed[:cap] if truncated_raw else trimmed)
    if not truncated_raw and _cells(text) <= cells:
        return text
    out, used = [], 0
    for ch in text:
        used += _cells(ch)
        if used > cells - 1:
            break
        out.append(ch)
    return "".join(out).rstrip() + ELLIPSIS


def _json(value: Any, *, indent: int | None = None) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=indent)
    except (TypeError, ValueError):
        return repr(value)


def _n(value: float) -> str:
    text = f"{value:.1f}"
    return text.removesuffix(".0")


def _sec(us: int) -> str:
    sign, us = ("-" if us < 0 else ""), abs(us)
    whole, part = divmod(us, 1_000_000)
    if part % 1000 == 0:
        return f"{sign}{whole}.{part // 1000:03d} s"
    return f"{sign}{whole}.{part:06d} s"


def _int(data: Any, key: str) -> int | None:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(data: Any, key: str, default: str = "") -> str:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, str) else default


def _list(data: Any, key: str) -> list[Any]:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, list) else []


def _dict(data: Any, key: str) -> dict[str, Any]:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, dict) else {}


def _order(key: Any) -> tuple[bool, int, str]:
    """Numbers in numeric order, then anything else by its text."""
    return (not isinstance(key, int), key if isinstance(key, int) else 0, str(key))


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


@dataclass
class _Ev:
    i: int  # its position in the ledger: what anchors and links use
    seq: str
    t: int | None  # virtual time; None if the line has none
    source: str
    kind: str
    data: dict[str, Any]
    raw: Any


@dataclass
class _Pair:
    number: Any
    start: _Ev | None = None
    outcome: _Ev | None = None
    timed_out: _Ev | None = None  # a write only: its caller stopped waiting


@dataclass
class _Playout:
    number: Any
    started: _Ev | None = None
    pauses: list[tuple[_Ev, _Ev | None]] = field(default_factory=list)
    finished: _Ev | None = None


_MAX_T_US = 1 << 62


class _Run:
    """A ledger indexed for drawing. Nothing here raises on a malformed line."""

    def __init__(self, events: list[Event]) -> None:
        self.evs: list[_Ev] = []
        for i, raw in enumerate(events):
            line = raw if isinstance(raw, dict) else {}
            t = _int(line, "t_us")
            if t is not None and abs(t) > _MAX_T_US:
                t = None
            seq = line.get("seq")
            self.evs.append(
                _Ev(
                    i=i,
                    seq=str(seq) if isinstance(seq, int) else "?",
                    t=t,
                    source=_str(line, "source", "?"),
                    kind=_str(line, "kind", "?"),
                    data=_dict(line, "data"),
                    raw=raw,
                )
            )
        first = self.evs[0] if self.evs else None
        self.header = first.data if first is not None and first.kind == "run.start" else {}
        self.scenario = _dict(self.header, "scenario")
        self.origin: _Ev | None = None
        self.hangup: _Ev | None = None
        self.speech_events: dict[Any, dict[str, _Ev]] = {}
        self.calls: dict[Any, _Pair] = {}
        self.tools: dict[Any, _Pair] = {}
        self.writes: dict[Any, _Pair] = {}
        self.utterances: dict[Any, _Ev] = {}
        self.segments: dict[Any, _Playout] = {}
        self.commands: list[_Ev] = []
        self.framework: list[_Ev] = []

        self.interims: list[_Ev] = []
        self.faults_injected: list[_Ev] = []
        self.truncations: list[_Ev] = []
        self.commits: list[_Ev] = []
        self.http_requests: list[_Ev] = []
        self.app_raises: list[_Ev] = []
        self.config_changes: list[_Ev] = []
        self.end: _Ev | None = None
        rows = {
            "user.transcript_interim": self.interims,
            "provider.fault_injected": self.faults_injected,
            "realtime.truncated": self.truncations,
            "memory.committed": self.commits,
            "http.requested": self.http_requests,
            "http.client_closed": self.http_requests,
            "app.raised": self.app_raises,
            "app.config_changed": self.config_changes,
        }

        def pair(table: dict[Any, _Pair], number: Any) -> _Pair | None:
            if not isinstance(number, (int, str)):
                return None
            return table.setdefault(number, _Pair(number))

        def segment(number: Any) -> _Playout | None:
            if not isinstance(number, (int, str)):
                return None
            return self.segments.setdefault(number, _Playout(number))

        for ev in self.evs:
            if ev.t is None:
                continue
            kind, d = ev.kind, ev.data
            if kind in rows:
                rows[kind].append(ev)
            elif kind == "run.end":
                self.end = ev
            elif kind == "user.origin":
                self.origin = self.origin or ev
            elif kind == "user.hangup":
                self.hangup = self.hangup or ev
            elif kind in ("user.vad_start", "user.vad_end", "user.transcript_final"):
                if isinstance(d.get("speech"), int):
                    self.speech_events.setdefault(d["speech"], {}).setdefault(kind, ev)
            elif kind in ("llm.request", "llm.response"):
                found = pair(self.calls, d.get("call"))
                if found is not None and kind == "llm.request" and found.start is None:
                    found.start = ev
                elif found is not None and kind == "llm.response" and found.outcome is None:
                    found.outcome = ev
            elif kind == "tool.called":
                found = pair(self.tools, d.get("tool"))
                if found is not None and found.start is None:
                    found.start = ev
            elif kind in ("tool.returned", "tool.raised", "tool.cancelled"):
                found = pair(self.tools, d.get("tool"))
                if found is not None and found.outcome is None:
                    found.outcome = ev
            elif kind == "effect.requested":
                found = pair(self.writes, d.get("request"))
                if found is not None and found.start is None:
                    found.start = ev
            elif kind in ("effect.committed", "effect.deduplicated", "effect.failed"):
                found = pair(self.writes, d.get("request"))
                if found is not None and found.outcome is None:
                    found.outcome = ev
            elif kind == "effect.timed_out":
                found = pair(self.writes, d.get("request"))
                if found is not None and found.timed_out is None:
                    found.timed_out = ev
            elif kind == "tts.synthesized":
                if isinstance(d.get("utterance"), (int, str)):
                    self.utterances.setdefault(d["utterance"], ev)
            elif kind == "playout.started":
                seg = segment(d.get("segment"))
                if seg is not None and seg.started is None:
                    seg.started = ev
            elif kind == "playout.paused":
                seg = segment(d.get("segment"))
                if seg is not None:
                    seg.pauses.append((ev, None))
            elif kind == "playout.resumed":
                seg = segment(d.get("segment"))
                if seg is not None and seg.pauses and seg.pauses[-1][1] is None:
                    seg.pauses[-1] = (seg.pauses[-1][0], ev)
            elif kind == "playout.finished":
                seg = segment(d.get("segment"))
                if seg is not None and seg.finished is None:
                    seg.finished = ev
            elif kind.startswith("sink."):
                self.commands.append(ev)
            elif kind.startswith("fw."):
                self.framework.append(ev)

        self.heard_stamps: set[int] = set()
        self.last_segment_of_utterance: dict[Any, Any] = {}
        for seg in self.segments.values():
            if seg.finished is None:
                continue
            fd = seg.finished.data
            for stamp in _list(fd, "words_played"):
                if isinstance(stamp, int):
                    self.heard_stamps.add(stamp)
            cut_stamp = fd.get("word_cut")
            if isinstance(cut_stamp, int):
                self.heard_stamps.add(cut_stamp)
            for utt in _list(fd, "utterances"):
                if isinstance(utt, (int, str)):
                    self.last_segment_of_utterance[utt] = seg.number

        times = [ev.t for ev in self.evs if ev.t is not None]
        self.base = self.origin.t if self.origin and self.origin.t is not None else 0
        self.t_lo = min([*times, self.base]) if times else 0
        self.t_hi = max(times) if times else 0

    @property
    def speeches(self) -> list[dict[str, Any]]:
        return [
            s
            for s in _list(self.scenario, "speeches")
            if _int(s, "speech") is not None
            and _int(s, "start_us") is not None
            and _int(s, "end_us") is not None
        ]

    @property
    def effect_tools(self) -> dict[str, str]:
        """Tools whose body the run replaced by one write: tool name -> intent."""
        return {
            _str(e, "tool"): _str(e, "intent")
            for e in _list(self.scenario, "effects")
            if _str(e, "tool")
        }

    @property
    def effect_badges(self) -> dict[str, str]:
        """Tool name -> badge describing how the run wired its declared Effect."""
        out: dict[str, str] = {}
        for e in _list(self.scenario, "effects"):
            tool = _str(e, "tool")
            if not tool:
                continue
            if e.get("replaces_body") is False:
                out[tool] = (
                    "[write stand-in on target]"
                    if _str(e, "target")
                    else "[write before tool body]"
                )
            else:
                out[tool] = "[body replaced by one write]"
        return out


@dataclass
class _Group:
    anchor: str
    short: str  # HTML: what it is, in a few words
    title: str  # HTML: the same, with what it says
    events: list[int]
    detail: str


class _Selections:
    def __init__(self, run: _Run, report: Report | None) -> None:
        self.groups: list[_Group] = []
        self.of_verdict: dict[int, _Group] = {}  # id(verdict) -> group
        self.of_finding: dict[int, _Group] = {}
        self.number: dict[int, int] = {}
        self.member: dict[int, list[_Group]] = {}  # event index -> its groups
        if report is None:
            return
        last = len(run.evs) - 1
        count = 0
        for result in report.results.values():
            for v in result.verdicts:
                count += 1
                self.number[id(v)] = count
                short = f"<b>{_e(v.contract)} {_e(OUTCOME_WORDS.get(v.outcome, v.outcome))}</b>"
                title = f"{short}, {_e(_instance(v.instance))}: {_e(v.summary)}"
                seqs = sorted({s for s in v.evidence if 0 <= s <= last})
                group = _Group(f"v{count}", short, title, seqs, f"d{count}")
                self._add(group)
                self.of_verdict[id(v)] = group
                for at, f in enumerate(v.findings, start=1):
                    seqs = sorted({s for s in f.seqs if 0 <= s <= last})
                    if not seqs:
                        continue
                    rule = f"{v.contract}/{f.code or f.rule}"
                    short = f"<b>{_e(rule)}</b>"
                    label = label_of(rule)
                    title = f"{short} ({_e(label)})" if label else short
                    group = _Group(
                        f"f{count}-{at}", short, f"{title}: {_e(f.detail)}", seqs, f"d{count}"
                    )
                    self._add(group)
                    self.of_finding[id(f)] = group

    def _add(self, group: _Group) -> None:
        self.groups.append(group)
        for index in group.events:
            self.member.setdefault(index, []).append(group)

    def classes(self, index: int) -> str:
        return " ".join([f"s{index}", *(g.anchor for g in self.member.get(index, []))])


def _instance(instance: dict[str, Any]) -> str:
    parts = []
    for key, value in instance.items():
        shown = value if isinstance(value, (str, int)) else _json(value)
        parts.append(f"{key} {shown}")
    return ", ".join(parts) or "the run"
