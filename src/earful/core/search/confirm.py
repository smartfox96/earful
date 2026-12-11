"""Confirm reported search failures in a fresh spawned process (D24)."""

from __future__ import annotations

from dataclasses import replace

from .. import case as cases
from ..predicate import Predicate
from .coverage import Exploration
from .results import Tried
from .runner import Event, Outcome, Run, attempt

# Cap fresh-process re-checks per predicate when a candidate fails to reproduce.
_MAX_RECHECKS = 3


def _distance(root: cases.Case, tried: Tried) -> tuple[int, int]:
    variable, to = tried.candidate.variable, tried.candidate.value_us
    if variable is None or to is None:
        return (1 if tried.candidate.base else 0, 0)
    was = cases.value(root, variable)
    moved = abs(to - was) if was is not None else to
    return (2 if tried.candidate.base else 1, moved)


def _pick_candidates(exploration: Exploration, predicate: Predicate) -> list[Tried]:
    """Order breaking candidates for ``predicate``: the representative ``breaks()`` chooses
    first, followed by candidates from distinct bases/faults up to ``_MAX_RECHECKS``."""
    breaking = exploration.breaking(predicate)
    if not breaking:
        return []
    ordered: list[Tried] = []
    seen_keys: set[str] = set()
    shrunk = exploration.shrunk.get(predicate)
    if shrunk is not None:
        key = cases.canonical(shrunk.case)
        for item in breaking:
            if cases.canonical(item.candidate.case) == key:
                ordered.append(item)
                seen_keys.add(key)
                break
    by_distance = sorted(breaking, key=lambda t: _distance(exploration.case, t))
    if by_distance and cases.canonical(by_distance[0].candidate.case) not in seen_keys:
        ordered.append(by_distance[0])
        seen_keys.add(cases.canonical(by_distance[0].candidate.case))
    seen_bases = {t.candidate.base for t in ordered}
    for item in by_distance:
        if len(ordered) >= _MAX_RECHECKS:
            break
        key = cases.canonical(item.candidate.case)
        if key not in seen_keys and item.candidate.base not in seen_bases:
            ordered.append(item)
            seen_keys.add(key)
            seen_bases.add(item.candidate.base)
    for item in by_distance:
        if len(ordered) >= _MAX_RECHECKS:
            break
        key = cases.canonical(item.candidate.case)
        if key not in seen_keys:
            ordered.append(item)
            seen_keys.add(key)
    return ordered


def _drop_predicate(outcome: Outcome, predicate: Predicate) -> Outcome:
    if predicate not in outcome.failures:
        return outcome
    return replace(outcome, failures=tuple(p for p in outcome.failures if p != predicate))


def _preserve_metamorphic(previous: Outcome, fresh: Outcome) -> Outcome:
    meta = tuple(p for p in previous.failures if p.contract == "METAMORPHIC")
    if not meta:
        return fresh
    merged_failures = tuple(dict.fromkeys((*fresh.failures, *meta)))
    merged_outcomes = dict(fresh.outcomes)
    if "METAMORPHIC" in previous.outcomes:
        merged_outcomes["METAMORPHIC"] = previous.outcomes["METAMORPHIC"]
    return replace(fresh, failures=merged_failures, outcomes=merged_outcomes)


def confirm_failures(exploration: Exploration, confirm_run: Run) -> None:
    """Re-run each failure ``exploration`` would report in ``confirm_run`` (a fresh process).
    Confirmed failures keep the fresh-process ledger and outcome; failures that only occurred
    under reused process state are cleared so the search does not report false positives."""
    predicates = [p for p in exploration.predicates() if p.contract != "METAMORPHIC"]
    if not predicates:
        return
    confirmed: dict[str, tuple[Outcome, list[Event] | None]] = {}

    def check_fresh(case: cases.Case) -> tuple[Outcome, list[Event] | None]:
        key = cases.canonical(case)
        if key not in confirmed:
            with exploration.runner.counting("confirm"):
                outcome, events = attempt(confirm_run, case, expect=exploration.runner.expect)
                exploration.runner.record(case, outcome, events)
            confirmed[key] = (outcome, events)
        return confirmed[key]

    def replace_tried(case_key: str, outcome: Outcome) -> None:
        for index, tried in enumerate(exploration.tried):
            if cases.canonical(tried.candidate.case) == case_key:
                exploration.tried[index] = Tried(
                    tried.candidate, _preserve_metamorphic(tried.outcome, outcome)
                )

    for predicate in predicates:
        reproduced = False
        if predicate in exploration.original.failures:
            outcome, _ = check_fresh(exploration.case)
            exploration.original = _preserve_metamorphic(exploration.original, outcome)
            reproduced = predicate in outcome.failures
        shrunk = exploration.shrunk.get(predicate)
        if shrunk is not None:
            shrunk_key = cases.canonical(shrunk.case)
            outcome, _ = check_fresh(shrunk.case)
            replace_tried(shrunk_key, outcome)
            if predicate in outcome.failures:
                reproduced = True
            else:
                exploration.shrunk.pop(predicate, None)
        if not reproduced:
            for item in _pick_candidates(exploration, predicate):
                key = cases.canonical(item.candidate.case)
                outcome, _ = check_fresh(item.candidate.case)
                replace_tried(key, outcome)
                if predicate in outcome.failures:
                    reproduced = True
                    break
        if not reproduced:
            for index, tried in enumerate(exploration.tried):
                if predicate in tried.outcome.failures:
                    exploration.tried[index] = Tried(
                        tried.candidate, _drop_predicate(tried.outcome, predicate)
                    )
            exploration.shrunk.pop(predicate, None)
