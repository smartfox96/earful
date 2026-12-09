"""Composable temporal trace algebra over ledger events (exported as ``earful.expect``)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .checker.report import FAIL, PASS, Finding, Verdict
from .temporal_trace import (
    Event,
    Formula,
    Trace,
    Witness,
    _Implies,
    agent_state,
    effect_committed,
    event,
    model_call,
    sink_audible,
    tool_call,
    user_speech,
    word_played,
)
from .timebase import seconds, to_us


class _Always(Formula):
    def __init__(self, inner: Formula, *, label: str | None = None) -> None:
        self.inner = inner
        self._label = label

    def to_json(self) -> dict[str, Any]:
        return {"op": "always", "inner": self.inner.to_json(), "label": self._label}

    def describe(self) -> str:
        return self._label or f"always({self.inner.describe()})"

    def _collect(self, trace: Trace, start: int) -> list[Witness]:
        failures: list[Witness] = []
        is_implies = isinstance(self.inner, _Implies)
        if isinstance(self.inner, _Implies):
            candidates = [i for i in trace.matches(self.inner.trigger) if i >= start]
        else:
            candidates = list(range(start, len(trace)))
        seen_tails: set[tuple[int, ...]] = set()
        for idx in candidates:
            res = self.inner.eval_at(trace, idx)
            if not res.ok:
                if not is_implies:
                    tail = res.seqs[1:] if len(res.seqs) > 1 else ()
                    if tail and tail in seen_tails:
                        continue
                    if tail:
                        seen_tails.add(tail)
                failures.append(res)
        return failures

    def eval_at(self, trace: Trace, index: int) -> Witness:
        failures = self._collect(trace, index)
        return failures[0] if failures else Witness(True)

    def check(self, trace: Trace) -> list[Witness]:
        return self._collect(trace, 0) if len(trace) else []


class _Eventually(Formula):
    def __init__(self, target: Formula) -> None:
        self.target = target

    def to_json(self) -> dict[str, Any]:
        return {"op": "eventually", "target": self.target.to_json()}

    def describe(self) -> str:
        return f"eventually({self.target.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        matches = trace.matches(self.target)
        pos = bisect_left(matches, index)
        if pos < len(matches):
            hit = matches[pos]
            return Witness(
                True,
                (trace.seqs[index], trace.seqs[hit]),
                delta_us=trace.times[hit] - trace.times[index],
            )
        last = len(trace) - 1
        delta = trace.times[last] - trace.times[index]
        return Witness(
            False,
            (trace.seqs[index], trace.seqs[last]),
            f"{self.target.describe()} never occurred after seq {trace.seqs[index]} "
            f"(elapsed {delta} us)",
            delta_us=delta,
        )


class _Within(Formula):
    def __init__(self, bound_s: float, target: Formula) -> None:
        self.bound_s = float(seconds("within bound", bound_s))
        self.bound_us = to_us(self.bound_s)
        self.target = target

    def to_json(self) -> dict[str, Any]:
        return {"op": "within", "target": self.target.to_json(), "bound_s": self.bound_s}

    def describe(self) -> str:
        return f"within({self.bound_s:g}s, {self.target.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        t0 = trace.times[index]
        deadline = t0 + self.bound_us
        matches = trace.matches(self.target)
        pos = bisect_left(matches, index)
        if pos < len(matches):
            hit = matches[pos]
            delta = trace.times[hit] - t0
            if trace.times[hit] <= deadline:
                return Witness(True, (trace.seqs[index], trace.seqs[hit]), delta_us=delta)
            late = trace.times[hit] - deadline
            return Witness(
                False,
                (trace.seqs[index], trace.seqs[hit]),
                f"{self.target.describe()} occurred at seq {trace.seqs[hit]} after "
                f"{delta} us ({late} us past {self.bound_us} us bound)",
                delta_us=delta,
            )
        last = len(trace) - 1
        delta = trace.times[last] - t0
        return Witness(
            False,
            (trace.seqs[index], trace.seqs[last]),
            f"{self.target.describe()} never occurred within {self.bound_us} us "
            f"(trace ended after {delta} us at seq {trace.seqs[last]})",
            delta_us=delta,
        )


class _Before(Formula):
    def __init__(self, first: Formula, second: Formula) -> None:
        self.first, self.second = first, second

    def to_json(self) -> dict[str, Any]:
        return {"op": "before", "first": self.first.to_json(), "second": self.second.to_json()}

    def describe(self) -> str:
        return f"before({self.first.describe()}, {self.second.describe()})"

    def _collect(self, trace: Trace, start: int) -> list[Witness]:
        first_matches = trace.matches(self.first)
        second_matches = trace.matches(self.second)
        pos_first = bisect_left(first_matches, start)
        earliest_first = first_matches[pos_first] if pos_first < len(first_matches) else None
        failures: list[Witness] = []
        for s_idx in second_matches:
            if s_idx < start:
                continue
            if earliest_first is not None and earliest_first < s_idx:
                continue
            if earliest_first is not None:
                delta = trace.times[earliest_first] - trace.times[s_idx]
                failures.append(
                    Witness(
                        False,
                        (trace.seqs[s_idx], trace.seqs[earliest_first]),
                        f"{self.second.describe()} occurred at seq {trace.seqs[s_idx]} before "
                        f"{self.first.describe()} at seq {trace.seqs[earliest_first]} "
                        f"({delta} us later)",
                        delta_us=delta,
                    )
                )
            else:
                failures.append(
                    Witness(
                        False,
                        (trace.seqs[s_idx],),
                        f"{self.second.describe()} occurred at seq {trace.seqs[s_idx]} without "
                        f"any preceding {self.first.describe()}",
                    )
                )
        return failures

    def eval_at(self, trace: Trace, index: int) -> Witness:
        failures = self._collect(trace, index)
        return failures[0] if failures else Witness(True)

    def check(self, trace: Trace) -> list[Witness]:
        return self._collect(trace, 0) if len(trace) else []


class _Previously(Formula):
    def __init__(self, past: Formula) -> None:
        self.past = past

    def to_json(self) -> dict[str, Any]:
        return {"op": "previously", "past": self.past.to_json()}

    def describe(self) -> str:
        return f"previously({self.past.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        matches = trace.matches(self.past)
        pos = bisect_right(matches, index - 1) - 1
        if pos >= 0:
            hit = matches[pos]
            return Witness(
                True,
                (trace.seqs[hit], trace.seqs[index]),
                delta_us=trace.times[index] - trace.times[hit],
            )
        return Witness(
            False,
            (trace.seqs[index],),
            f"{self.past.describe()} had not occurred before seq {trace.seqs[index]}",
        )


class _HoldsUntil(Formula):
    def __init__(self, state: Formula, release: Formula, *, must_release: bool = False) -> None:
        self.state, self.release, self.must_release = state, release, must_release

    def to_json(self) -> dict[str, Any]:
        return {
            "op": "holds_until",
            "state": self.state.to_json(),
            "release": self.release.to_json(),
            "must_release": self.must_release,
        }

    def describe(self) -> str:
        return f"holds_until({self.state.describe()}, {self.release.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        releases = trace.matches(self.release)
        pos = bisect_left(releases, index)
        end = releases[pos] if pos < len(releases) else len(trace)
        for j in range(index, end):
            res = self.state.eval_at(trace, j)
            if not res.ok:
                delta = trace.times[j] - trace.times[index]
                return Witness(
                    False,
                    tuple(dict.fromkeys((trace.seqs[index], trace.seqs[j], *res.seqs))),
                    f"{self.state.describe()} failed at seq {trace.seqs[j]} ({delta} us after "
                    f"seq {trace.seqs[index]}) before {self.release.describe()}",
                    delta_us=delta,
                )
        if self.must_release and pos >= len(releases):
            last = len(trace) - 1
            delta = trace.times[last] - trace.times[index]
            return Witness(
                False,
                (trace.seqs[index], trace.seqs[last]),
                f"{self.release.describe()} never occurred after seq {trace.seqs[index]} "
                f"(elapsed {delta} us)",
                delta_us=delta,
            )
        return Witness(True, (trace.seqs[index],))


def always(formula: Formula) -> Formula:
    return _Always(formula)


def never(formula: Formula) -> Formula:
    return _Always(~formula, label=f"never({formula.describe()})")


def eventually(formula: Formula) -> Formula:
    return _Eventually(formula)


def within(bound_s: float, target: Formula) -> Formula:
    return _Within(bound_s, target)


def before(first: Formula, second: Formula) -> Formula:
    return _Before(first, second)


def previously(past_event: Formula) -> Formula:
    return _Previously(past_event)


def henceforth(future_formula: Formula) -> Formula:
    return _Always(future_formula, label=f"henceforth({future_formula.describe()})")


def holds_until(state: Formula, release: Formula, *, must_release: bool = False) -> Formula:
    return _HoldsUntil(state, release, must_release=must_release)


@dataclass(frozen=True)
class Expectation:
    """A named temporal expectation evaluated against a ledger."""

    name: str
    formula: Formula

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "formula": self.formula.to_json()}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Expectation:
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("name"), str)
            or not data["name"].strip()
        ):
            raise ValueError("expectation needs a nonempty name")
        return cls(data["name"], Formula.from_json(data.get("formula", {})))

    def findings(self, events: Sequence[Event]) -> tuple[Finding, ...]:
        """Structured findings for every violation of this expectation on ``events``."""
        trace = Trace(events)
        return tuple(
            Finding(rule=self.name, detail=w.detail, seqs=w.seqs) for w in self.formula.check(trace)
        )

    def evaluate(self, events: Sequence[Event]) -> Verdict:
        """Evaluate this expectation on ``events`` and return a structured ``Verdict``."""
        trace = Trace(events)
        witnesses = self.formula.check(trace)
        findings = tuple(Finding(rule=self.name, detail=w.detail, seqs=w.seqs) for w in witnesses)
        evidence = tuple(dict.fromkeys(seq for w in witnesses for seq in w.seqs))
        deltas = [w.delta_us for w in witnesses if w.delta_us is not None]
        measures: dict[str, Any] = {"formula": self.formula.describe()}
        if deltas:
            measures["deltas_us"] = deltas
            measures["max_delta_us"] = max(deltas)
        if findings:
            return Verdict(
                contract="expect",
                instance={"expectation": self.name},
                outcome=FAIL,
                summary=f"expectation {self.name!r} failed ({len(findings)} violation(s))",
                findings=findings,
                evidence=evidence,
                measures=measures,
            )
        return Verdict(
            contract="expect",
            instance={"expectation": self.name},
            outcome=PASS,
            summary=f"expectation {self.name!r} held",
            measures=measures,
        )


_FormulaT = Formula
_ExpectationT = Expectation


class _ExpectNamespace:
    """Callable expectation builder exposing all temporal selectors and combinators."""

    Expectation = _ExpectationT
    Formula = _FormulaT
    Trace = Trace
    Witness = Witness
    event = staticmethod(event)
    user_speech = staticmethod(user_speech)
    model_call = staticmethod(model_call)
    tool_call = staticmethod(tool_call)
    effect_committed = staticmethod(effect_committed)
    word_played = staticmethod(word_played)
    sink_audible = staticmethod(sink_audible)
    agent_state = staticmethod(agent_state)
    always = staticmethod(always)
    never = staticmethod(never)
    eventually = staticmethod(eventually)
    within = staticmethod(within)
    before = staticmethod(before)
    previously = staticmethod(previously)
    henceforth = staticmethod(henceforth)
    holds_until = staticmethod(holds_until)

    def __call__(self, name: str, formula: _FormulaT) -> _ExpectationT:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("expectation name must be a nonempty string")
        return _ExpectationT(name=name, formula=formula)


expect = _ExpectNamespace()

__all__ = [
    "Expectation",
    "Formula",
    "Trace",
    "Witness",
    "agent_state",
    "always",
    "before",
    "effect_committed",
    "event",
    "eventually",
    "expect",
    "henceforth",
    "holds_until",
    "model_call",
    "never",
    "previously",
    "sink_audible",
    "tool_call",
    "user_speech",
    "within",
    "word_played",
]
