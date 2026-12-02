"""Reduce a case while a boolean property holds (shared by metamorphic and differential search)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field

from . import case as cases
from .case import Variable
from .search import DELAY_LIMIT_US, Spent, Window, measure_window
from .shrink import _isolate, _remove, _settle, differences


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
    seen: Callable[[cases.Case], bool],
    spent: Callable[[], bool],
    *,
    resolution_us: int = 10_000,
    reach_us: int = 15_000_000,
) -> Window | None:
    at = cases.value(case, variable)
    if at is None:
        return None

    def probe(to: int) -> bool | None:
        moved = cases.with_value(case, variable, to)
        if moved is None:
            return None
        if not seen(moved) and spent():
            raise Spent
        return holds(moved)

    try:
        return measure_window(
            at,
            variable,
            probe,
            resolution_us=resolution_us,
            reach_us=reach_us,
            refine_instant=False,
        )
    except Spent:
        return None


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

    def was_seen(candidate: cases.Case) -> bool:
        return cases.canonical(candidate) in seen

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
    current = _isolate(author, current, check, steps)
    current = _remove(current, check, spent, steps, drop_speeches=drop_speeches)

    def measured(target: cases.Case, variable: Variable) -> Window | None:
        return _measure_window(target, variable, check, was_seen, spent)

    current, windows = _settle(
        current, author, check, measured, steps, delay_limit_us=delay_limit_us
    )

    # Measure speech positions left where the author put them too, for the record.
    for index in range(len(current["speeches"])):
        variable = Variable("speech.position", index)
        if any(w.variable == variable for w in windows):
            continue
        found = measured(current, variable)
        if found is None:
            break
        windows.append(found)

    remaining = [d.label for d in differences(author, current)] if author is not None else []
    return Reduced(current, steps, evaluations, not spent(), remaining, windows)


__all__ = ["Reduced", "reduce_case"]
