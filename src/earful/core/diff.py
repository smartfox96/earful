"""Differential version search and ledger comparison across two runs or environments."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from . import case as cases
from . import crosscheck
from .checker import check
from .checker.records import plain
from .reduce import reduce_case
from .schema import validity
from .search import (
    DEFAULT_VARIABLES,
    DELAY_LIMIT_US,
    OFFSETS_US,
    WAIT_US,
    Each,
    Event,
    Run,
    Runner,
    Window,
    candidates,
    check_arguments,
    delay_handles,
    faulted_versions,
    hangup_handle,
    speech_handles,
    transitions,
)
from .search.random_search import check_samples, sample_occurrences, sample_random_candidates

DIFF_ASPECTS = ("effects", "spoken", "liveness", "verdicts", "memory")


@dataclass(frozen=True)
class AspectDiff:
    """One behavioral difference observed between run A and run B on the same case."""

    aspect: str
    detail: str

    def to_json(self) -> dict[str, str]:
        return {"aspect": self.aspect, "detail": self.detail}


@dataclass(frozen=True)
class DiffResult:
    """Outcome of differential search between two implementations or releases."""

    diverged: bool
    aspects: tuple[str, ...]
    label_a: str
    label_b: str
    original_diverged: bool = False
    differences: tuple[AspectDiff, ...] = ()
    found_case: cases.Case | None = None
    minimal_case: cases.Case | None = None
    steps: tuple[str, ...] = ()
    windows: tuple[Window, ...] = ()
    candidates_tried: int = 0
    runs_a: int = 0
    runs_b: int = 0
    errors: tuple[str, ...] = field(default_factory=tuple)

    def to_json(self) -> dict[str, Any]:
        return {
            "diverged": self.diverged,
            "original_diverged": self.original_diverged,
            "aspects": list(self.aspects),
            "label_a": self.label_a,
            "label_b": self.label_b,
            "candidates_tried": self.candidates_tried,
            "runs_a": self.runs_a,
            "runs_b": self.runs_b,
            "differences": [d.to_json() for d in self.differences],
            "found_case": self.found_case,
            "minimal_case": self.minimal_case,
            "steps": list(self.steps),
            "windows": [w.to_json() for w in self.windows],
            "errors": list(self.errors),
        }

    def describe(self) -> str:
        status = "DIVERGED" if self.diverged else "AGREES"
        aspects = ", ".join(self.aspects)
        lines = [
            f"diff {status}: {self.label_a} vs {self.label_b} (aspects: {aspects})",
            (
                f"  candidates tried: {self.candidates_tried} "
                f"(runs: {self.runs_a} on {self.label_a}, {self.runs_b} on {self.label_b})"
            ),
        ]
        for d in self.differences:
            lines.append(f"  [{d.aspect}] {d.detail}")
        if self.steps:
            lines.append("  shrink:")
            for step in self.steps:
                lines.append(f"    - {step}")
        for w in self.windows:
            lines.append(
                f"  window {w.variable}: {w.lo_us / 1e6:.3f} s .. {w.hi_us / 1e6:.3f} s "
                f"({w.lo_end} .. {w.hi_end})"
            )
        for err in self.errors:
            lines.append(f"  error: {err}")
        return "\n".join(lines)


def _spoken_diff(a: list[Event], b: list[Event]) -> list[AspectDiff]:
    segs_a = [
        (plain(s["text"]), s["played"], s["interrupted"], s["audible"])
        for s in crosscheck.segments(a)
    ]
    segs_b = [
        (plain(s["text"]), s["played"], s["interrupted"], s["audible"])
        for s in crosscheck.segments(b)
    ]
    if segs_a == segs_b:
        return []
    return [AspectDiff("spoken", f"B played {segs_b!r}; A played {segs_a!r}")]


def _liveness_diff(a: list[Event], b: list[Event]) -> list[AspectDiff]:
    out: list[AspectDiff] = []
    stalled_a = bool(a and a[-1]["data"].get("stalled"))
    stalled_b = bool(b and b[-1]["data"].get("stalled"))
    if stalled_a != stalled_b:
        out.append(AspectDiff("liveness", f"stalled: B={stalled_b}, A={stalled_a}"))
    l1_a = check(a).results["L1"].outcome
    l1_b = check(b).results["L1"].outcome
    if l1_a != l1_b:
        out.append(AspectDiff("liveness", f"L1 outcome: B={l1_b}, A={l1_a}"))
    return out


def _verdicts_diff(a: list[Event], b: list[Event]) -> list[AspectDiff]:
    out: list[AspectDiff] = []
    outcomes_a, outcomes_b = check(a).outcomes(), check(b).outcomes()
    if outcomes_a != outcomes_b:
        changed = {
            k: (outcomes_a.get(k), outcomes_b.get(k))
            for k in sorted(outcomes_a.keys() | outcomes_b.keys())
            if outcomes_a.get(k) != outcomes_b.get(k)
        }
        out.append(AspectDiff("verdicts", f"contract outcomes changed (A->B): {changed}"))
    rules_a, rules_b = crosscheck.broken(a), crosscheck.broken(b)
    if rules_a != rules_b:
        out.append(AspectDiff("verdicts", f"broken rules: B={list(rules_b)}, A={list(rules_a)}"))
    return out


def _memory_diff(a: list[Event], b: list[Event]) -> list[AspectDiff]:
    tol = crosscheck.Tolerance(time_us=0, words=0)
    out = [AspectDiff("memory", d.detail) for d in crosscheck.memory_diffs(a, b, tol)]

    def _keys(events: list[Event]) -> set[str]:
        found: set[str] = set()
        for e in events:
            if e["kind"] == "llm.request":
                found.add(f"model call {e['data']['call']}")
            elif e["kind"] == "history.final":
                found.add("the final history")
        return found

    ours, theirs = _keys(a), _keys(b)
    for missing in sorted(ours - theirs):
        out.append(AspectDiff("memory", f"{missing} present in A only"))
    for extra in sorted(theirs - ours):
        out.append(AspectDiff("memory", f"{extra} present in B only"))

    def _committed(events: list[Event]) -> list[tuple[Any, ...]]:
        return [
            crosscheck._item(e["data"]["item"])
            for e in events
            if e["kind"] == "memory.committed" and isinstance(e["data"].get("item"), dict)
        ]

    comm_a, comm_b = _committed(a), _committed(b)
    if comm_a != comm_b:
        out.append(
            AspectDiff(
                "memory",
                f"memory.committed differs: B recorded {len(comm_b)} commit(s); "
                f"A recorded {len(comm_a)}",
            )
        )
    return out


def compare_ledgers(
    events_a: list[Event],
    events_b: list[Event],
    *,
    aspects: Sequence[str] = ("effects",),
) -> list[AspectDiff]:
    """Compare two valid ledgers across the requested behavioral ``aspects``."""
    if not aspects:
        raise ValueError(f"aspects must not be empty; choose from {list(DIFF_ASPECTS)}")
    unknown = sorted(set(aspects) - set(DIFF_ASPECTS))
    if unknown:
        raise ValueError(f"unknown diff aspects {unknown}; choose from {list(DIFF_ASPECTS)}")
    invalid_a, invalid_b = validity(events_a), validity(events_b)
    if invalid_a or invalid_b:
        if invalid_a != invalid_b:
            return [AspectDiff("validity", f"validity differs: B={invalid_b}, A={invalid_a}")]
        return [AspectDiff("validity", f"both ledgers are invalid: {invalid_a}")]
    diffs: list[AspectDiff] = []
    for aspect in aspects:
        if aspect == "effects":
            diffs.extend(
                AspectDiff("effects", d.detail) for d in crosscheck.effect_diffs(events_a, events_b)
            )
        elif aspect == "spoken":
            diffs.extend(_spoken_diff(events_a, events_b))
        elif aspect == "liveness":
            diffs.extend(_liveness_diff(events_a, events_b))
        elif aspect == "verdicts":
            diffs.extend(_verdicts_diff(events_a, events_b))
        elif aspect == "memory":
            diffs.extend(_memory_diff(events_a, events_b))
    return diffs


def _candidates_for(
    case: cases.Case,
    events: list[Event],
    runner: Runner,
    variables: tuple[str, ...],
    faults: tuple[str, ...],
    wait_us: int,
    offsets_us: tuple[int, ...],
    *,
    each: Each = map,
) -> Iterator[list[cases.Case]]:
    out: dict[str, cases.Case] = {}
    base_key = cases.canonical(case)

    def add(cand: cases.Case) -> None:
        key = cases.canonical(cand)
        if key != base_key and key not in out:
            out[key] = cand

    speech_kinds = [k for k in variables if k in cases.SPEECH_KINDS]
    # Try exact transition placements (offset 0) across all handles first, then micro-offsets.
    ordered_offsets = (
        tuple(o for o in offsets_us if o == 0),
        tuple(o for o in offsets_us if o != 0),
    )
    for phase in ordered_offsets:
        if not phase:
            yield []
            continue
        if speech_kinds:
            without = [cases.without_speech(case, idx) for idx in range(len(case["speeches"]))]
            for idx, alone in enumerate(runner.ledgers(without, each)):
                if alone is None:
                    continue
                handles = speech_handles(case, idx, events, speech_kinds)
                tried, _ = candidates(
                    case,
                    handles,
                    transitions(alone, words=False),
                    offsets_us=phase,
                    delay_limit_us=DELAY_LIMIT_US,
                    apart=True,
                )
                for c in tried:
                    add(c.case)

        delay_kinds = [k for k in variables if k in cases.DELAY_KINDS]
        if delay_kinds:
            tried, _ = candidates(
                case,
                delay_handles(events, delay_kinds),
                transitions(events, words=False),
                offsets_us=phase,
                delay_limit_us=DELAY_LIMIT_US,
            )
            for c in tried:
                add(c.case)

        if cases.HANGUP in variables:
            stays = (
                events
                if case["hangup_us"] is None
                else runner.ledgers([cases.without_hangup(case)], each)[0]
            )
            if stays is not None:
                tried, _ = candidates(
                    case,
                    [hangup_handle(case, stays)],
                    transitions(stays, words=False),
                    offsets_us=phase,
                    delay_limit_us=DELAY_LIMIT_US,
                    apart=True,
                )
                for c in tried:
                    add(c.case)

        yield list(out.values())
        out.clear()

    if faults:
        for faulted in faulted_versions(case, events, faults, wait_us):
            add(faulted.case)

    yield list(out.values())


def diff_runs(
    case: cases.Case,
    run_a: Run,
    run_b: Run,
    *,
    aspects: Sequence[str] = ("effects",),
    variables: Iterable[str] = DEFAULT_VARIABLES,
    faults: Iterable[str] | None = (),
    fault_profile: str | None = None,
    offsets_us: Iterable[int] = OFFSETS_US,
    wait_us: int = WAIT_US,
    max_runs: int | None = None,
    shrink: bool = True,
    label_a: str = "A",
    label_b: str = "B",
    random: int = 0,
    each_a: Each | None = None,
    each_b: Each | None = None,
) -> DiffResult:
    """Search ``case`` for behavioral divergence between ``run_a`` and ``run_b``, then shrink."""
    check_samples(random)
    chosen = tuple(aspects)
    if not chosen:
        raise ValueError(f"aspects must not be empty; choose from {list(DIFF_ASPECTS)}")
    unknown = sorted(set(chosen) - set(DIFF_ASPECTS))
    if unknown:
        raise ValueError(f"unknown diff aspects {unknown}; choose from {list(DIFF_ASPECTS)}")
    var_tuple, fault_tuple = check_arguments(case, variables, faults, fault_profile=fault_profile)
    runner_a, runner_b = Runner(run_a), Runner(run_b)

    map_a = map if each_a is None else each_a
    map_b = map if each_b is None else each_b

    def compare_one(
        cand: cases.Case, ev_a: list[Event] | None, ev_b: list[Event] | None
    ) -> list[AspectDiff]:
        if ev_a is None and ev_b is None:
            return []
        if ev_a is None:
            msg = f"{label_a} failed ({runner_a.outcome(cand).reason}); {label_b} ran"
            return [AspectDiff("validity", msg)]
        if ev_b is None:
            msg = f"{label_b} failed ({runner_b.outcome(cand).reason}); {label_a} ran"
            return [AspectDiff("validity", msg)]
        return compare_ledgers(ev_a, ev_b, aspects=chosen)

    def ledgers(
        batch: list[cases.Case],
    ) -> tuple[list[list[Event] | None], list[list[Event] | None]]:
        if each_a is not None and each_b is not None:
            with ThreadPoolExecutor(max_workers=1) as pool:
                left = pool.submit(runner_a.ledgers, batch, map_a)
                right = runner_b.ledgers(batch, map_b)
                return left.result(), right
        return runner_a.ledgers(batch, map_a), runner_b.ledgers(batch, map_b)

    (base_a,), (base_b,) = ledgers([case])
    diffs = compare_one(case, base_a, base_b)
    found_case: cases.Case | None = case if diffs else None
    original_diverged = bool(diffs)
    tried = 1

    if found_case is None and base_a is not None and base_b is not None:
        offsets = tuple(offsets_us)
        sides = ((base_a, runner_a, map_a), (base_b, runner_b, map_b))
        groups = [
            _candidates_for(
                case, events, runner, var_tuple, fault_tuple, wait_us, offsets, each=each
            )
            for events, runner, each in sides
        ]
        candidates_by_key: dict[str, cases.Case] = {}
        for left_group, right_group in zip(*groups):
            for cand in (*left_group, *right_group):
                candidates_by_key.setdefault(cases.canonical(cand), cand)
        if random:
            samples_from = [base_a]
            faults_a, delays_a = sample_occurrences(case, base_a, var_tuple, fault_tuple, wait_us)
            faults_b, delays_b = sample_occurrences(case, base_b, var_tuple, fault_tuple, wait_us)
            if set(faults_b) - set(faults_a) or set(delays_b) - set(delays_a):
                samples_from.append(base_b)
            for events in samples_from:
                for sampled in sample_random_candidates(
                    case,
                    events,
                    var_tuple,
                    fault_tuple,
                    samples=random,
                    wait_us=wait_us,
                    delay_limit_us=DELAY_LIMIT_US,
                ):
                    candidates_by_key.setdefault(cases.canonical(sampled.case), sampled.case)
        wanted = list(candidates_by_key.values())
        size = 1 if each_a is None and each_b is None else 16
        at = 0
        while at < len(wanted) and found_case is None:
            room = (
                size
                if max_runs is None
                else min(size, max_runs - max(runner_a.runs, runner_b.runs))
            )
            if room <= 0:
                break
            batch = wanted[at : at + room]
            left_batch, right_batch = ledgers(batch)
            at += len(batch)
            for cand, left_ev, right_ev in zip(batch, left_batch, right_batch):
                tried += 1
                if cand_diffs := compare_one(cand, left_ev, right_ev):
                    found_case, diffs = cand, cand_diffs
                    break

    if found_case is None:
        errs = tuple(
            f"{label} baseline could not be judged: {r.outcome(case).reason}"
            for label, r, ev in ((label_a, runner_a, base_a), (label_b, runner_b, base_b))
            if ev is None
        )
        return DiffResult(
            diverged=False,
            aspects=chosen,
            label_a=label_a,
            label_b=label_b,
            candidates_tried=tried,
            runs_a=runner_a.runs,
            runs_b=runner_b.runs,
            errors=errs,
        )

    minimal = found_case
    steps: tuple[str, ...] = ()
    windows: tuple[Window, ...] = ()
    if shrink:
        target_aspects = tuple(a for a in chosen if any(d.aspect == a for d in diffs)) or chosen
        budget = 80 if max_runs is None else max(1, max_runs - max(runner_a.runs, runner_b.runs))

        both_valid = (
            runner_a.ledger(found_case) is not None and runner_b.ledger(found_case) is not None
        )

        def _holds(cand: cases.Case) -> bool:
            (ev_a,), (ev_b,) = ledgers([cand])
            if ev_a is None or ev_b is None:
                return False if both_valid else (ev_a is None) != (ev_b is None)
            return bool(compare_ledgers(ev_a, ev_b, aspects=target_aspects))

        reduced = reduce_case(found_case, _holds, author=case, max_runs=budget)
        minimal = reduced.case
        steps = tuple(reduced.steps)
        windows = tuple(reduced.windows)
        min_diffs = compare_one(minimal, runner_a.ledger(minimal), runner_b.ledger(minimal))
        if min_diffs:
            diffs = min_diffs

    return DiffResult(
        diverged=True,
        aspects=chosen,
        label_a=label_a,
        label_b=label_b,
        original_diverged=original_diverged,
        differences=tuple(diffs),
        found_case=found_case,
        minimal_case=minimal,
        steps=steps,
        windows=windows,
        candidates_tried=tried,
        runs_a=runner_a.runs,
        runs_b=runner_b.runs,
    )


__all__ = [
    "DIFF_ASPECTS",
    "AspectDiff",
    "DiffResult",
    "compare_ledgers",
    "diff_runs",
]
