"""Zero-config metamorphic oracles: sub-threshold noise invariance and keyed retry idempotency."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import case as cases
from .case import Variable
from .metamorphic_oracles import (
    _committed_effects,  # noqa: F401
    _spoken_segments,  # noqa: F401
    noise_diverges,
    noise_separated,
    retry_diverges,
    valid_noise_variant,
)
from .predicate import Predicate
from .reduce import reduce_case
from .search import DELAY_LIMIT_US, WAIT_US, Event, Run, Runner, Window, transitions
from .search.space import SearchSpace

RELATIONS = ("noise-invariance", "retry-idempotency")


@dataclass(frozen=True)
class MetamorphicFinding:
    """One metamorphic relation violation and its minimal reproducing case."""

    relation: str
    status: str  # "pass", "fail", "not_applicable", "incomplete", "invalid_baseline"
    reasons: tuple[str, ...] = ()
    case: cases.Case | None = None
    minimal: cases.Case | None = None
    windows: tuple[Window, ...] = ()
    steps: tuple[str, ...] = ()
    candidates_tried: int = 0
    candidates_judged: int = 0
    candidates_not_built: int = 0
    reduction_complete: bool = True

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
            "candidates_judged": self.candidates_judged,
            "candidates_not_built": self.candidates_not_built,
            "reduction_complete": self.reduction_complete,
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
        return not self.errors and all(r.status in ("pass", "not_applicable") for r in self.results)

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


def _insert_noise(
    case: cases.Case, start_us: int, duration_us: int, min_silence_us: int = 0
) -> cases.Case | None:
    if not noise_separated(case["speeches"], start_us, start_us + duration_us, min_silence_us):
        return None
    out = cases.with_speech_inserted(
        case,
        {
            "start_us": start_us,
            "end_us": start_us + duration_us,
            "transcript": "",
            "stt_delay_us": 0,
            "expects_reply": False,
            "backchannel": False,
            "retires": [],
        },
    )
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
    min_silence = int(header["providers"]["vad"].get("min_silence_us", 0))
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
        cand = _insert_noise(case, at_us, duration_us, min_silence)
        if cand is None:
            continue
        key = cases.canonical(cand)
        if key not in seen:
            seen.add(key)
            out.append(cand)
    return out


def _finish_relation(
    relation: str,
    total: int,
    tried: int,
    judged: int,
    unjudged: int,
    stopped: bool,
    not_built: int,
    delay_limit_us: int,
) -> MetamorphicFinding:
    if not (stopped or not_built or unjudged or judged == 0):
        return MetamorphicFinding(
            relation, "pass", candidates_tried=tried, candidates_judged=judged
        )
    why: list[str] = []
    if stopped:
        why.append(f"budget stopped after {tried} of {total} candidate(s)")
    if not_built:
        why.append(f"{not_built} variant(s) exceeded delay_limit_us ({delay_limit_us} us)")
    if unjudged:
        why.append(f"{unjudged} candidate(s) could not be judged")
    return MetamorphicFinding(
        relation,
        "incomplete",
        tuple(why),
        candidates_tried=tried,
        candidates_judged=judged,
        candidates_not_built=not_built,
    )


def _sweep_candidates(
    relation: str,
    case: cases.Case,
    base_events: list[Event],
    runner: Runner,
    candidates: list[cases.Case],
    *,
    diverges: Any,
    holds: Any,
    shrink: bool,
    run_limit: int | None,
    delay_limit_us: int,
    drop_speeches: bool,
    not_built: int = 0,
) -> MetamorphicFinding:
    if not candidates and not not_built:
        return MetamorphicFinding(relation, "not_applicable")
    tried = judged = unjudged = 0
    stopped = False
    for cand in candidates:
        if run_limit is not None and runner.runs >= run_limit:
            stopped = True
            break
        tried += 1
        events = runner.ledger(cand)
        if events is None:
            unjudged += 1
            continue
        judged += 1
        reasons = diverges(base_events, events)
        if not reasons:
            continue
        minimal: cases.Case = cand
        windows: tuple[Window, ...] = ()
        steps: tuple[str, ...] = ()
        reduction_complete = True
        if shrink:
            budget = 80 if run_limit is None else max(1, run_limit - runner.runs)
            reduced = reduce_case(
                cand,
                holds,
                author=case,
                max_runs=budget,
                delay_limit_us=delay_limit_us,
                drop_speeches=drop_speeches,
            )
            minimal, windows, steps = reduced.case, tuple(reduced.windows), tuple(reduced.steps)
            reduction_complete = reduced.complete
            min_events = runner.ledger(minimal)
            if min_events is not None:
                reasons = diverges(base_events, min_events) or reasons
        return MetamorphicFinding(
            relation,
            "fail",
            tuple(reasons),
            cand,
            minimal,
            windows,
            steps,
            candidates_tried=tried,
            candidates_judged=judged,
            candidates_not_built=not_built,
            reduction_complete=reduction_complete,
        )
    return _finish_relation(
        relation, len(candidates), tried, judged, unjudged, stopped, not_built, delay_limit_us
    )


def _run_noise_invariance(
    case: cases.Case,
    base_events: list[Event],
    runner: Runner,
    *,
    shrink: bool,
    run_limit: int | None,
    delay_limit_us: int = DELAY_LIMIT_US,
) -> MetamorphicFinding:
    def _holds(c: cases.Case) -> bool:
        if not valid_noise_variant(c, base_events):
            return False
        ev = runner.ledger(c)
        return ev is not None and bool(noise_diverges(base_events, ev))

    return _sweep_candidates(
        "noise-invariance",
        case,
        base_events,
        runner,
        _noise_candidates(case, base_events),
        diverges=noise_diverges,
        holds=_holds,
        shrink=shrink,
        run_limit=run_limit,
        delay_limit_us=delay_limit_us,
        drop_speeches=False,
    )


def _run_retry_idempotency(
    case: cases.Case,
    base_events: list[Event],
    runner: Runner,
    *,
    wait_us: int,
    shrink: bool,
    run_limit: int | None,
    delay_limit_us: int = DELAY_LIMIT_US,
) -> MetamorphicFinding:
    mode = base_events[0]["data"]["scenario"]["providers"]["backend"]["mode"]
    requests = [e["data"] for e in base_events if e["kind"] == "effect.requested"]
    if mode != "keyed" or not requests:
        return MetamorphicFinding("retry-idempotency", "not_applicable")
    space = SearchSpace(delay_limit_us)
    made_by = cases.http_writes(base_events)
    variants: list[cases.Case] = []
    not_built = 0
    for req in requests:
        nth, latency = req["request"], req["latency_us"]
        if not space.allows(wait_us):
            not_built += 1
            continue
        if nth in made_by:
            reset = cases.with_fault(case, "http.connection_reset", made_by[nth], wait_us)
            variants += [reset] if reset is not None else []
        elif (base_fault := cases.with_fault(case, "backend.timeout", nth, wait_us)) is not None:
            variants.append(base_fault)
            if latency < wait_us:
                slow_us = wait_us + 500_000
                if not space.allows(slow_us):
                    not_built += 1
                elif (
                    slower := cases.with_value(
                        base_fault, Variable("backend.latency", nth), slow_us
                    )
                ) is not None:
                    variants.append(slower)

    def _holds(c: cases.Case) -> bool:
        if not c["faults"]:
            return False
        ev = runner.ledger(c)
        return ev is not None and bool(retry_diverges(base_events, ev))

    return _sweep_candidates(
        "retry-idempotency",
        case,
        base_events,
        runner,
        variants,
        diverges=retry_diverges,
        holds=_holds,
        shrink=shrink,
        run_limit=run_limit,
        delay_limit_us=delay_limit_us,
        drop_speeches=False,
        not_built=not_built,
    )


def metamorphic(
    case: cases.Case,
    run: Run | Runner,
    *,
    relations: Iterable[str] = RELATIONS,
    shrink: bool = True,
    max_runs: int | None = None,
    wait_us: int = WAIT_US,
    delay_limit_us: int = DELAY_LIMIT_US,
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
        failed = tuple(MetamorphicFinding(rel, "invalid_baseline", (err,)) for rel in chosen)
        return MetamorphicReport(case, failed, runner.runs - start_runs, (err,))
    results: list[MetamorphicFinding] = []
    for rel in chosen:
        if rel == "noise-invariance":
            results.append(
                _run_noise_invariance(
                    case,
                    base_events,
                    runner,
                    shrink=shrink,
                    run_limit=run_limit,
                    delay_limit_us=delay_limit_us,
                )
            )
        elif rel == "retry-idempotency":
            results.append(
                _run_retry_idempotency(
                    case,
                    base_events,
                    runner,
                    wait_us=wait_us,
                    shrink=shrink,
                    run_limit=run_limit,
                    delay_limit_us=delay_limit_us,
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
    "valid_noise_variant",
]
