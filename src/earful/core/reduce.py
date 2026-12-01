"""Reduce a case while a boolean property holds (shared by metamorphic and differential search)."""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import case as cases
from .case import Variable
from .search import DELAY_LIMIT_US, Window
from .shrink import _up_to, applied, ddmin, differences, settled
from .shrink_diff import moved_times as _moved_times


def _keeping(case: cases.Case, name: str, keep: Sequence[int]) -> cases.Case:
    return {**copy.deepcopy(case), name: [copy.deepcopy(case[name][i]) for i in keep]}


@dataclass
class Reduced:
    """The smallest case found for which a boolean relation still holds."""

    case: cases.Case
    steps: list[str] = field(default_factory=list)
    runs: int = 0
    complete: bool = True
    differences: list[str] = field(default_factory=list)
    windows: list[Window] = field(default_factory=list)


def _measure_window(
    case: cases.Case,
    variable: Variable,
    holds: Callable[[cases.Case], bool],
    spent: Callable[[], bool],
    *,
    resolution_us: int = 10_000,
    reach_us: int = 15_000_000,
) -> Window | None:
    at = cases.value(case, variable)
    if at is None:
        return None

    def probe_end(direction: int) -> tuple[int, str] | None:
        good, step = at, resolution_us
        while True:
            if spent():
                return None
            probe = at + direction * min(step, reach_us)
            moved = cases.with_value(case, variable, probe)
            if moved is None:
                bad, reason = probe, "blocked"
                break
            if not holds(moved):
                bad, reason = probe, "passes"
                break
            good = probe
            if step >= reach_us:
                return good, "reach"
            step *= 2
        lo, hi = good, bad
        while abs(hi - lo) > resolution_us:
            if spent():
                return None
            mid = (lo + hi) // 2
            moved = cases.with_value(case, variable, mid)
            if moved is not None and holds(moved):
                lo = mid
            else:
                hi = mid
        return lo, reason

    left = probe_end(-1)
    if left is None:
        return None
    right = probe_end(1)
    if right is None:
        return None
    return Window(variable, left[0], right[0], left[1], right[1], resolution_us)


def reduce_case(
    case: cases.Case,
    holds: Callable[[cases.Case], bool],
    *,
    author: cases.Case | None = None,
    max_runs: int = 120,
    delay_limit_us: int = DELAY_LIMIT_US,
    drop_speeches: bool = True,
) -> Reduced:
    """Reduce ``case`` towards ``author`` while ``holds(candidate)`` remains true."""
    seen: dict[str, bool] = {}
    evaluations = 0

    def spent() -> bool:
        return evaluations >= max_runs

    def check(candidate: cases.Case) -> bool:
        nonlocal evaluations
        if cases.validate(candidate):
            return False
        key = cases.canonical(candidate)
        if key in seen:
            return seen[key]
        if spent():
            return False
        evaluations += 1
        result = bool(holds(candidate))
        seen[key] = result
        return result

    current = copy.deepcopy(case)
    if not check(current):
        raise ValueError("reduce_case needs a starting case for which the predicate holds")

    steps: list[str] = []
    if author is not None:
        all_diffs = differences(author, current)
        if all_diffs and check(applied(author, all_diffs)):
            needed = ddmin(all_diffs, lambda chosen: check(applied(author, chosen)))
            if len(needed) < len(all_diffs):
                current = applied(author, needed)
                steps.append(
                    f"kept {len(needed)} of {len(all_diffs)} differences from the author's scenario"
                )

    removed = True
    while removed and not spent():
        removed = False
        if current["hangup_us"] is not None and check(cases.without_hangup(current)):
            current = cases.without_hangup(current)
            steps.append("removed the hangup")
            removed = True
        buckets: list[tuple[str, str]] = [("delays", "declared delays"), ("faults", "faults")]
        if drop_speeches:
            buckets.insert(0, ("speeches", "speeches"))
        for name, plural in buckets:
            items: list[Any] = current[name]
            if items and not spent():

                def fails(
                    keep: list[int], whole: dict[str, Any] = current, field_name: str = name
                ) -> bool:
                    return check(_keeping(whole, field_name, keep))

                kept = ddmin(range(len(items)), fails)
                if len(kept) < len(items):
                    current = _keeping(current, name, kept)
                    steps.append(f"removed {len(items) - len(kept)} of {len(items)} {plural}")
                    removed = True

    windows: list[Window] = []
    for variable in _moved_times(author, current):
        found = _measure_window(current, variable, check, spent)
        if found is None:
            break
        depends = "passes" in (found.lo_end, found.hi_end)
        at = cases.value(current, variable) or 0
        waits = variable.kind in (*cases.DELAY_KINDS, cases.WAIT)
        inside = _up_to(found, max(delay_limit_us, at)) if waits else found
        to = settled(inside, at) if depends and inside is not None else None
        if to is not None and to != cases.value(current, variable):
            candidate = cases.with_value(current, variable, to)
            if candidate is not None and check(candidate):
                current = candidate
                steps.append(f"{variable}: settled at {to} us, inside {found.lo_us}..{found.hi_us}")
        windows.append(found)

    # Measure speech positions left where the author put them too, for the record.
    for index in range(len(current["speeches"])):
        variable = Variable("speech.position", index)
        if any(w.variable == variable for w in windows):
            continue
        found = _measure_window(current, variable, check, spent)
        if found is None:
            break
        windows.append(found)

    remaining = [d.label for d in differences(author, current)] if author is not None else []
    return Reduced(current, steps, evaluations, not spent(), remaining, windows)


__all__ = ["Reduced", "reduce_case"]
