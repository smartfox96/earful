"""The shrinker: reduce a failing case to the smallest one that fails the same way, and
set its times away from the edges of the failure."""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar

from . import case as cases
from .case import Variable
from .predicate import ExpectationPredicate, Predicate
from .search import DELAY_LIMIT_US, Run, Runner, Spent, Window, window
from .shrink_diff import Difference, applied, differences, moved_times, nearest

T = TypeVar("T")

# From the roundest time to the finest the shrinker will settle for, in microseconds.
GRIDS_US = (1_000_000, 500_000, 100_000, 50_000, 10_000, 1_000)
# How far from the one known edge of a half-open window a settled time stays: one VAD tick.
MARGIN_US = 50_000


def _keeping(case: cases.Case, name: str, keep: Sequence[int]) -> cases.Case:
    if name == "speeches":
        return cases.keeping_speeches(case, keep)
    return {**copy.deepcopy(case), name: [copy.deepcopy(case[name][i]) for i in keep]}


def _retarget_fault_counts(
    reduced: cases.Case,
    breaks: Callable[[cases.Case], bool],
    spent: Callable[[], bool],
) -> tuple[cases.Case, str] | None:
    """When removing a speech leaves a fault targeting a later occurrence count, try each
    earlier count ``1..nth-1`` of that fault's kind in the reduced case."""
    for idx, fault in enumerate(reduced["faults"]):
        nth = fault["nth"]
        if nth <= 1 or fault["of"] in cases.SPEECH_FAULT_KINDS:
            continue
        for candidate_nth in range(1, nth):
            if spent():
                return None
            trial = copy.deepcopy(reduced)
            trial["faults"][idx]["nth"] = candidate_nth
            # Also retarget a paired backend.latency delay when retargeting a backend fault.
            if fault["of"] in cases.FAULT_KINDS:
                paired = [
                    d for d in trial["delays"] if d["of"] == "backend.latency" and d["nth"] == nth
                ]
                if paired:
                    existing = next(
                        (
                            d
                            for d in trial["delays"]
                            if d["of"] == "backend.latency" and d["nth"] == candidate_nth
                        ),
                        None,
                    )
                    if existing is not None:
                        existing["us"] = paired[0]["us"]
                        trial["delays"] = [
                            d
                            for d in trial["delays"]
                            if not (d["of"] == "backend.latency" and d["nth"] == nth)
                        ]
                    else:
                        paired[0]["nth"] = candidate_nth
            if breaks(trial):
                return trial, f"{fault['of']} #{nth} -> #{candidate_nth}"
    return None


def ddmin(items: Sequence[T], fails: Callable[[list[T]], bool]) -> list[T]:
    """Zeller and Hildebrandt's ddmin: a 1-minimal sub-list of ``items``, in order, for which
    ``fails`` is true. Raises ``ValueError`` if ``fails(list(items))`` is false. The empty
    list is tried first, which ddmin itself takes for granted does not fail."""
    current = list(items)
    if not fails(current):
        raise ValueError("ddmin needs a failing start")
    if fails([]):
        return []
    chunks = 2
    while len(current) >= 2:
        size = len(current) / chunks
        parts = [current[round(i * size) : round((i + 1) * size)] for i in range(chunks)]
        parts = [p for p in parts if p]
        reduced = False
        for part in parts:  # does one part alone still fail?
            if len(part) < len(current) and fails(part):
                current, chunks, reduced = part, 2, True
                break
        if not reduced and chunks > 2:
            for i in range(len(parts)):  # does the rest, without one part?
                rest = [x for j, part in enumerate(parts) if j != i for x in part]
                if fails(rest):
                    current, chunks, reduced = rest, max(chunks - 1, 2), True
                    break
        if not reduced:
            if chunks >= len(current):
                break
            chunks = min(chunks * 2, len(current))
    return current


def settled(found: Window, at: int) -> int | None:
    """Where to leave a variable that is now ``at``: the roundest value in the middle half
    of its window, nearest the centre, or None for a window with no width. An end the search
    gave up on is no edge: the value then comes from within a second of the other, or of ``at``."""
    if found.width_us <= 0:
        return None
    lo_edge, hi_edge = found.lo_end != "reach", found.hi_end != "reach"
    if lo_edge and hi_edge:
        quarter = found.width_us // 4
        lo, hi, aim = found.lo_us + quarter, found.hi_us - quarter, (found.lo_us + found.hi_us) // 2
    elif lo_edge:
        lo = aim = min(found.lo_us + MARGIN_US, found.hi_us)
        hi = min(lo + 1_000_000, found.hi_us)
    elif hi_edge:
        hi = aim = max(found.hi_us - MARGIN_US, found.lo_us)
        lo = max(hi - 1_000_000, found.lo_us)
    else:
        lo, hi, aim = max(at - 500_000, found.lo_us), min(at + 500_000, found.hi_us), at
    for grid in GRIDS_US:
        first = -(-lo // grid) * grid
        if first <= hi:
            below = aim // grid * grid
            last = hi // grid * grid
            return min(
                (p for p in (below, below + grid, first, last) if lo <= p <= hi),
                key=lambda p: (abs(p - aim), p),
            )
    return None


def _up_to(found: Window, most: int) -> Window | None:
    # The cut is no edge of the failure, so it is marked as an end the search gave up on.
    if found.hi_us <= most:
        return found
    return replace(found, hi_us=most, hi_end="reach") if found.lo_us <= most else None


@dataclass
class Shrunk:
    case: cases.Case
    steps: list[str] = field(default_factory=list)  # what was done, in order
    runs: int = 0  # how many times the system was run
    complete: bool = True  # false: the run budget was spent before nothing more could go
    differences: list[str] = field(default_factory=list)  # from the author's scenario
    windows: list[Window] = field(default_factory=list)  # how far each time can move


def _isolate(
    author: cases.Case | None,
    current: cases.Case,
    breaks: Callable[[cases.Case], bool],
    steps: list[str],
) -> cases.Case:
    """Delta-debug differences between ``author`` and ``current``."""
    if author is None:
        return current
    all_of_them = differences(author, current)
    if all_of_them and breaks(applied(author, all_of_them)):
        needed = ddmin(all_of_them, lambda chosen: breaks(applied(author, chosen)))
        if len(needed) < len(all_of_them):
            current = applied(author, needed)
            steps.append(
                f"kept {len(needed)} of {len(all_of_them)} differences from the author's scenario"
            )
    return current


def _remove(
    current: cases.Case,
    breaks: Callable[[cases.Case], bool],
    spent: Callable[[], bool],
    steps: list[str],
    *,
    drop_speeches: bool = True,
) -> cases.Case:
    """Repeatedly remove unnecessary hangup, speeches, delays, and faults until fixpoint."""
    buckets: list[tuple[str, str]] = [("delays", "declared delays"), ("faults", "faults")]
    if drop_speeches:
        buckets.insert(0, ("speeches", "speeches"))
    removed = True
    while removed and not spent():
        removed = False
        if current["hangup_us"] is not None and breaks(cases.without_hangup(current)):
            current = cases.without_hangup(current)
            steps.append("removed the hangup")
            removed = True
        for name, plural in buckets:
            items = current[name]
            if items and not spent():

                def fails(
                    keep: list[int], whole: dict[str, Any] = current, name: str = name
                ) -> bool:
                    return breaks(_keeping(whole, name, keep))

                kept = ddmin(range(len(items)), fails)
                if len(kept) < len(items):
                    current = _keeping(current, name, kept)
                    steps.append(f"removed {len(items) - len(kept)} of {len(items)} {plural}")
                    removed = True
        if (
            not removed
            and drop_speeches
            and current["speeches"]
            and current["faults"]
            and not spent()
        ):
            for idx in range(len(current["speeches"])):
                if spent():
                    break
                dropped = cases.without_speech(current, idx)
                found_retarget = _retarget_fault_counts(dropped, breaks, spent)
                if found_retarget is not None:
                    current, note = found_retarget
                    steps.append(f"removed speech {idx} and retargeted {note}")
                    removed = True
                    break
    return current


def _settle(
    current: cases.Case,
    author: cases.Case | None,
    breaks: Callable[[cases.Case], bool],
    measured: Callable[[cases.Case, Variable], Window | None],
    steps: list[str],
    *,
    delay_limit_us: int = DELAY_LIMIT_US,
) -> tuple[cases.Case, list[Window]]:
    """Measure each moved time variable and settle it away from the failure's edges."""
    windows: list[Window] = []
    moved = False
    for variable in moved_times(author, current):
        found = measured(current, variable)
        if found is None:
            break
        # A time is moved only if the failure has an edge along it.
        depends = "passes" in (found.lo_end, found.hi_end)
        at = cases.value(current, variable) or 0
        # A delay is settled below the limit, even where the failure holds far beyond it.
        waits = variable.kind in (*cases.DELAY_KINDS, cases.WAIT)
        inside = _up_to(found, max(delay_limit_us, at)) if waits else found
        to = settled(inside, at) if depends and inside is not None else None
        if to is not None and to != cases.value(current, variable):
            candidate = cases.with_value(current, variable, to)
            if candidate is not None and breaks(candidate):
                current = candidate
                moved = True
                steps.append(f"{variable}: settled at {to} us, inside {found.lo_us}..{found.hi_us}")
        windows.append(found)
    if moved:
        refreshed: list[Window] = []
        for variable in moved_times(author, current):
            found = measured(current, variable)
            if found is None:
                break
            refreshed.append(found)
        if len(refreshed) == len(moved_times(author, current)):
            windows = refreshed
    return current, windows


def shrink(
    case: cases.Case,
    run: Run | Runner,
    predicate: Predicate,
    *,
    author: cases.Case | None = None,
    max_runs: int = 600,
    delay_limit_us: int = DELAY_LIMIT_US,
) -> Shrunk:
    """Reduce ``case`` towards ``author``, the scenario as written, while it still breaks
    ``predicate``. Once ``max_runs`` is spent, returns what it has with ``complete`` false.
    Raises ``ValueError`` if ``case`` does not break ``predicate`` to begin with."""
    expect = (predicate.expectation,) if isinstance(predicate, ExpectationPredicate) else ()
    if isinstance(run, Runner):
        if expect and any(exp not in run.expect for exp in expect):
            runner = Runner(run.run, expect=tuple(dict.fromkeys((*run.expect, *expect))))
        else:
            runner = run
    else:
        runner = Runner(run, expect=expect)
    start = runner.runs
    if cases.validate(case) or not runner.breaks(case, predicate):
        raise ValueError(f"the case does not break {predicate}; there is nothing to reduce")
    current = copy.deepcopy(case)
    steps: list[str] = []

    def spent() -> bool:
        return runner.runs - start >= max_runs

    def breaks(candidate: cases.Case) -> bool:
        return (
            not cases.validate(candidate)
            and (runner.seen(candidate) or not spent())
            and runner.breaks(candidate, predicate)
        )

    current = _isolate(author, current, breaks, steps)
    # Removing one kind of thing can make another removable, so the passes repeat until a
    # whole round removes nothing.
    current = _remove(current, breaks, spent, steps)

    def measured(target: cases.Case, variable: Variable) -> Window | None:
        """None if the budget ran out first: a window half measured is no measurement."""
        try:
            return window(runner, target, variable, predicate, spent=spent)
        except Spent:
            return None

    current, windows = _settle(
        current, author, breaks, measured, steps, delay_limit_us=delay_limit_us
    )
    if author is not None and not spent():
        remaining_changes = differences(author, current)
        restored = applied(author, remaining_changes)
        if remaining_changes and restored == current:
            needed = ddmin(remaining_changes, lambda chosen: breaks(applied(author, chosen)))
            if len(needed) < len(remaining_changes):
                current = applied(author, needed)
                steps.append(
                    f"kept {len(needed)} of {len(remaining_changes)} remaining differences"
                )
                windows.clear()
                for variable in moved_times(author, current):
                    found = measured(current, variable)
                    if found is None:
                        break
                    windows.append(found)

    # Speeches left where the author put them are measured too, for the record.
    for index in range(len(current["speeches"])):
        variable = Variable("speech.position", index)
        if not any(w.variable == variable for w in windows):
            found = measured(current, variable)
            if found is not None:
                windows.append(found)

    remaining = [d.label for d in differences(author, current)] if author is not None else []
    return Shrunk(current, steps, runner.runs - start, not spent(), remaining, windows)


__all__ = [
    "GRIDS_US",
    "MARGIN_US",
    "Difference",
    "Shrunk",
    "applied",
    "ddmin",
    "differences",
    "nearest",
    "settled",
    "shrink",
]
