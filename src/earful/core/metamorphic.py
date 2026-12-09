"""Zero-config metamorphic oracles: sub-threshold noise invariance and keyed retry idempotency."""

from __future__ import annotations

import copy
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import case as cases
from .case import Variable
from .checker import FAIL, check
from .checker.records import plain
from .predicate import Predicate
from .reduce import reduce_case
from .schema import validity
from .search import WAIT_US, Event, Run, Runner, Window, transitions

RELATIONS = ("noise-invariance", "retry-idempotency")


@dataclass(frozen=True)
class MetamorphicFinding:
    """One metamorphic relation violation and its minimal reproducing case."""

    relation: str
    status: str  # "pass", "fail", "not_applicable"
    reasons: tuple[str, ...] = ()
    case: cases.Case | None = None
    minimal: cases.Case | None = None
    windows: tuple[Window, ...] = ()
    steps: tuple[str, ...] = ()
    candidates_tried: int = 0

    @property
    def predicate(self) -> Predicate:
        return Predicate("METAMORPHIC", self.relation)

    def to_json(self) -> dict[str, Any]:
        return {
            "relation": self.relation,
            "predicate": str(self.predicate),
            "status": self.status,
            "reasons": list(self.reasons),
            "candidates_tried": self.candidates_tried,
            "case": self.case,
            "minimal": self.minimal,
            "steps": list(self.steps),
            "windows": [w.to_json() for w in self.windows],
        }


@dataclass(frozen=True)
class MetamorphicReport:
    """Outcome of running metamorphic relations on one scenario."""

    case: cases.Case
    results: tuple[MetamorphicFinding, ...] = ()
    runs: int = 0
    errors: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def passed(self) -> bool:
        return not self.errors and all(r.status != "fail" for r in self.results)

    @property
    def failures(self) -> tuple[MetamorphicFinding, ...]:
        return tuple(r for r in self.results if r.status == "fail")

    def predicates(self) -> list[Predicate]:
        return [r.predicate for r in self.failures]

    def to_json(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "runs": self.runs,
            "errors": list(self.errors),
            "results": [r.to_json() for r in self.results],
        }

    def describe(self) -> str:
        lines = [f"metamorphic: {len(self.results)} relation(s), {self.runs} run(s)"]
        for r in self.results:
            head = f"  {r.predicate}: {r.status} ({r.candidates_tried} candidate(s))"
            lines.append(head)
            for reason in r.reasons:
                lines.append(f"    - {reason}")
        return "\n".join(lines)


def _committed_effects(events: list[Event]) -> Counter[tuple[str, str]]:
    req = {
        e["data"]["request"]: (e["data"]["intent"], repr(e["data"]["payload"]))
        for e in events
        if e["kind"] == "effect.requested"
    }
    counts: Counter[tuple[str, str]] = Counter()
    for e in events:
        if e["kind"] == "effect.committed":
            info = req.get(e["data"]["request"], (e["data"]["intent"], ""))
            counts[info] += 1
    return counts


def _spoken_segments(events: list[Event]) -> list[str]:
    out = []
    for e in events:
        if e["kind"] == "playout.finished" and e["data"].get("audible"):
            text = plain(e["data"].get("text_played", ""))
            if text:
                out.append(text)
    return out


def _tool_outcomes(events: list[Event]) -> dict[str, Counter[str]]:
    names = {e["data"]["tool"]: e["data"]["name"] for e in events if e["kind"] == "tool.called"}
    out: dict[str, Counter[str]] = {}
    for e in events:
        if e["kind"] in ("tool.returned", "tool.raised", "tool.cancelled"):
            name = names.get(e["data"]["tool"], str(e["data"]["tool"]))
            out.setdefault(name, Counter())[e["kind"]] += 1
    return out


def noise_diverges(base: list[Event], noisy: list[Event]) -> list[str]:
    """Why ``noisy`` diverges from ``base`` under sub-threshold wordless noise, if at all."""
    reasons: list[str] = []
    bad = validity(noisy)
    if bad:
        return [f"noisy run invalid: {'; '.join(bad)}"]
    base_stalled = bool(base[-1]["data"].get("stalled"))
    noisy_stalled = bool(noisy[-1]["data"].get("stalled"))
    if noisy_stalled and not base_stalled:
        reasons.append("pipeline/session stalled under sub-threshold noise")
    base_pauses = sum(e["kind"] == "playout.paused" for e in base)
    noisy_pauses = sum(e["kind"] == "playout.paused" for e in noisy)
    if noisy_pauses > base_pauses:
        reasons.append(
            f"sub-threshold noise paused playout ({noisy_pauses} vs {base_pauses} baseline)"
        )
    base_fx, noisy_fx = _committed_effects(base), _committed_effects(noisy)
    if base_fx != noisy_fx:
        reasons.append(
            f"committed backend effects diverged: {dict(noisy_fx)} vs baseline {dict(base_fx)}"
        )
    base_tools, noisy_tools = _tool_outcomes(base), _tool_outcomes(noisy)
    for name, counts in noisy_tools.items():
        base_cancelled = base_tools.get(name, Counter()).get("tool.cancelled", 0)
        if counts.get("tool.cancelled", 0) > base_cancelled:
            reasons.append(f"tool {name!r} was cancelled by sub-threshold noise")
    base_l1 = check(base).results["L1"].outcome
    noisy_l1 = check(noisy).results["L1"].outcome
    if noisy_l1 == FAIL and base_l1 != FAIL:
        reasons.append("liveness (L1) failed under sub-threshold noise")
    base_spoken, noisy_spoken = _spoken_segments(base), _spoken_segments(noisy)
    if base_spoken != noisy_spoken:
        reasons.append(
            f"spoken replies diverged under sub-threshold noise: "
            f"{noisy_spoken!r} vs baseline {base_spoken!r}"
        )
    return reasons


def retry_diverges(base: list[Event], retried: list[Event]) -> list[str]:
    """Why a keyed timeout retry run diverges from ``base`` in committed effects."""
    bad = validity(retried)
    if bad:
        return [f"retry run invalid: {'; '.join(bad)}"]
    base_fx, retried_fx = _committed_effects(base), _committed_effects(retried)
    if base_fx != retried_fx:
        return [
            (
                f"committed effects diverged under keyed timeout: "
                f"{dict(retried_fx)} vs baseline {dict(base_fx)}"
            )
        ]
    return []


def _insert_noise(case: cases.Case, start_us: int, duration_us: int) -> cases.Case | None:
    out = copy.deepcopy(case)
    out["speeches"].append(
        {
            "start_us": start_us,
            "end_us": start_us + duration_us,
            "transcript": "",
            "stt_delay_us": 0,
            "expects_reply": False,
            "backchannel": False,
            "retires": [],
        }
    )
    out["speeches"].sort(key=lambda s: s["start_us"])
    return None if cases.validate(out) else out


def _noise_candidates(case: cases.Case, base_events: list[Event]) -> list[cases.Case]:
    header = base_events[0]["data"]["scenario"]
    origin = next((e["t_us"] for e in base_events if e["kind"] == "user.origin"), 0)
    min_int = header["session"].get("min_interruption_duration_us")
    if min_int is None:
        min_int = 500_000
    if min_int <= 20_000:
        return []
    min_speech = header["providers"]["vad"].get("min_speech_us", 0)
    floor_us = max(20_000, min_speech) if min_speech < min_int else 20_000
    duration_us = min(min_int - 1, max(floor_us, min_int // 2))
    points: set[int] = set()
    for tr in transitions(base_events, words=False):
        rel = tr.t_us - origin
        if rel >= 0:
            points.add(rel)
    # Also place noise inside active tool calls and audio playout spans.
    tool_starts = {e["data"]["tool"]: e["t_us"] for e in base_events if e["kind"] == "tool.called"}
    for e in base_events:
        if e["kind"] == "tool.returned" and e["data"]["tool"] in tool_starts:
            mid = (tool_starts[e["data"]["tool"]] + e["t_us"]) // 2 - origin
            if mid >= 0:
                points.add(mid)
    out: list[cases.Case] = []
    seen: set[str] = set()
    for at_us in sorted(points):
        cand = _insert_noise(case, at_us, duration_us)
        if cand is None:
            continue
        key = cases.canonical(cand)
        if key not in seen:
            seen.add(key)
            out.append(cand)
    return out


def _run_noise_invariance(
    case: cases.Case,
    base_events: list[Event],
    runner: Runner,
    *,
    shrink: bool,
    run_limit: int | None,
) -> MetamorphicFinding:
    candidates = _noise_candidates(case, base_events)
    tried = 0
    for cand in candidates:
        if run_limit is not None and runner.runs >= run_limit:
            break
        tried += 1
        events = runner.ledger(cand)
        if events is None:
            outcome = runner.outcome(cand)
            if outcome.invalid:
                reasons = [f"noisy run invalid: {'; '.join(outcome.invalid)}"]
                return MetamorphicFinding(
                    "noise-invariance", "fail", tuple(reasons), cand, cand, candidates_tried=tried
                )
            continue
        reasons = noise_diverges(base_events, events)
        if not reasons:
            continue
        minimal = cand
        windows: tuple[Window, ...] = ()
        steps: tuple[str, ...] = ()
        if shrink:
            budget = 80 if run_limit is None else max(1, run_limit - runner.runs)

            def _holds(c: cases.Case) -> bool:
                if not any(s["transcript"] == "" for s in c["speeches"]):
                    return False
                ev = runner.ledger(c)
                if ev is None:
                    return bool(runner.outcome(c).invalid)
                return bool(noise_diverges(base_events, ev))

            reduced = reduce_case(cand, _holds, author=case, max_runs=budget, drop_speeches=False)
            minimal, windows, steps = reduced.case, tuple(reduced.windows), tuple(reduced.steps)
            min_events = runner.ledger(minimal)
            if min_events is not None:
                reasons = noise_diverges(base_events, min_events) or reasons
        return MetamorphicFinding(
            "noise-invariance",
            "fail",
            tuple(reasons),
            cand,
            minimal,
            windows,
            steps,
            candidates_tried=tried,
        )
    return MetamorphicFinding("noise-invariance", "pass", candidates_tried=tried)


def _run_retry_idempotency(
    case: cases.Case,
    base_events: list[Event],
    runner: Runner,
    *,
    wait_us: int,
    shrink: bool,
    run_limit: int | None,
) -> MetamorphicFinding:
    mode = base_events[0]["data"]["scenario"]["providers"]["backend"]["mode"]
    requests = [e["data"] for e in base_events if e["kind"] == "effect.requested"]
    if mode != "keyed" or not requests:
        return MetamorphicFinding("retry-idempotency", "not_applicable")
    tried = 0
    made_by = cases.http_writes(base_events)
    for req in requests:
        if run_limit is not None and runner.runs >= run_limit:
            break
        nth, latency = req["request"], req["latency_us"]
        variants: list[cases.Case] = []
        if nth in made_by:
            # A timeout is the client's: the server's "applied, the caller told of a failure".
            reset = cases.with_fault(case, "http.connection_reset", made_by[nth], wait_us)
            variants += [reset] if reset is not None else []
        elif (base_fault := cases.with_fault(case, "backend.timeout", nth, wait_us)) is not None:
            variants.append(base_fault)
            # Also try the commit-after-timeout ordering.
            if latency < wait_us:
                slower = cases.with_value(
                    base_fault, Variable("backend.latency", nth), wait_us + 500_000
                )
                if slower is not None:
                    variants.append(slower)
        for cand in variants:
            if run_limit is not None and runner.runs >= run_limit:
                break
            tried += 1
            events = runner.ledger(cand)
            if events is None:
                continue
            reasons = retry_diverges(base_events, events)
            if not reasons:
                continue
            minimal = cand
            windows: tuple[Window, ...] = ()
            steps: tuple[str, ...] = ()
            if shrink:
                budget = 80 if run_limit is None else max(1, run_limit - runner.runs)

                def _holds(c: cases.Case) -> bool:
                    ev = runner.ledger(c)
                    return ev is not None and bool(retry_diverges(base_events, ev))

                reduced = reduce_case(cand, _holds, author=case, max_runs=budget)
                minimal = reduced.case
                windows = tuple(reduced.windows)
                steps = tuple(reduced.steps)
                min_events = runner.ledger(minimal)
                if min_events is not None:
                    reasons = retry_diverges(base_events, min_events) or reasons
            return MetamorphicFinding(
                "retry-idempotency",
                "fail",
                tuple(reasons),
                cand,
                minimal,
                windows,
                steps,
                candidates_tried=tried,
            )
    return MetamorphicFinding("retry-idempotency", "pass", candidates_tried=tried)


def metamorphic(
    case: cases.Case,
    run: Run | Runner,
    *,
    relations: Iterable[str] = RELATIONS,
    shrink: bool = True,
    max_runs: int | None = None,
    wait_us: int = WAIT_US,
) -> MetamorphicReport:
    """Evaluate zero-config metamorphic relations on ``case`` and shrink any violation."""
    chosen: Sequence[str] = tuple(relations)
    unknown = sorted(set(chosen) - set(RELATIONS))
    if unknown:
        raise ValueError(f"unknown metamorphic relations {unknown}; choose from {list(RELATIONS)}")
    if errors := cases.validate(case):
        raise ValueError("not an earful.case/1 document: " + "; ".join(errors))
    runner = run if isinstance(run, Runner) else Runner(run)
    start_runs = runner.runs
    run_limit = None if max_runs is None else start_runs + max_runs
    base_events = runner.ledger(case)
    if base_events is None:
        outcome = runner.outcome(case)
        err = f"baseline run could not be judged: {outcome.reason}"
        return MetamorphicReport(case, (), runner.runs - start_runs, (err,))
    results: list[MetamorphicFinding] = []
    for rel in chosen:
        if rel == "noise-invariance":
            results.append(
                _run_noise_invariance(case, base_events, runner, shrink=shrink, run_limit=run_limit)
            )
        elif rel == "retry-idempotency":
            results.append(
                _run_retry_idempotency(
                    case, base_events, runner, wait_us=wait_us, shrink=shrink, run_limit=run_limit
                )
            )
    return MetamorphicReport(case, tuple(results), runner.runs - start_runs)


__all__ = [
    "RELATIONS",
    "MetamorphicFinding",
    "MetamorphicReport",
    "metamorphic",
    "noise_diverges",
    "retry_diverges",
]
