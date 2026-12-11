"""Reduce and replay a bundle whose evidence is a pair of ledgers."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from . import case as cases
from .checker import FAIL, PASS, check
from .metamorphic import noise_diverges, retry_diverges, valid_noise_variant
from .predicate import Predicate, failures
from .reduce import Reduced, reduce_case
from .search import CaseRefused, Event, Outcome, Run, Runner, judged
from .temporal import Expectation


def divergence(relation: str) -> Callable[[list[Event], list[Event]], list[str]]:
    return {"noise-invariance": noise_diverges, "retry-idempotency": retry_diverges}[relation]


def reduce_variant(
    case: cases.Case, author: cases.Case, runner: Runner, relation: str, max_runs: int
) -> Reduced:
    base = runner.ledger(author)
    if base is None:
        raise ValueError(f"baseline could not be judged: {runner.outcome(author).reason}")
    baseline: list[Event] = base
    diverges = divergence(relation)
    noise = relation == "noise-invariance"

    def holds(candidate: cases.Case) -> bool:
        if noise and not valid_noise_variant(candidate, baseline):
            return False
        if not noise and not candidate["faults"]:
            return False
        events = runner.ledger(candidate)
        if events is None:
            return False
        return bool(diverges(baseline, events))

    return reduce_case(case, holds, author=author, max_runs=max_runs, drop_speeches=False)


def framework_of(events: list[Event]) -> dict[str, str]:
    header = events[0].get("data") if events and isinstance(events[0], dict) else None
    if not isinstance(header, dict) or not isinstance(header.get("framework"), dict):
        raise ValueError("the replay returned a ledger without a framework header")  # noqa: TRY004
    return dict(header["framework"])


def _run_side(run: Run, case: cases.Case) -> tuple[Outcome, list[Event] | None]:
    try:
        events = run(case)
    except (OSError, CaseRefused, SystemExit) as exc:
        return Outcome(case, invalid=(f"refused: {exc}",)), None
    except Exception as exc:  # noqa: BLE001
        return Outcome(case, invalid=(f"{type(exc).__name__}: {exc}",)), None
    return judged(case, events), events


def replay_pair(
    run: Run, original: cases.Case, minimal: cases.Case, predicate: Predicate
) -> tuple[Outcome, str, dict[str, str], list[str]]:
    base, left = _run_side(run, original)
    variant, right = _run_side(run, minimal)
    unapplied: list[str] = []
    framework: dict[str, str] = {}
    for events in (left, right):
        if events is not None:
            framework = framework_of(events)
            unapplied.extend(check(events).unapplied)
    if base.invalid or variant.invalid or left is None or right is None:
        variant.invalid = base.invalid + variant.invalid
    else:
        reasons = divergence(predicate.rule)(left, right)
        if reasons:
            variant.failures += (predicate,)
            variant.outcomes[predicate.contract] = FAIL
        else:
            variant.outcomes[predicate.contract] = PASS
    return variant, base.hash or "", framework, unapplied


def verify_confirmed_capture(
    found_events: list[Event],
    minimal_events: list[Event],
    predicate: Predicate,
    *,
    relation: bool,
    exp: Expectation | None,
    not_kept: str,
) -> None:
    """Ensure fresh-process confirmation produced valid, reproducing original and minimal runs."""
    minimal_report = check(minimal_events)
    if not minimal_report.valid:
        raise ValueError(f"the reduced case was not valid evidence in a fresh process; {not_kept}")
    if not relation and exp is None:
        if predicate not in failures(minimal_report):
            raise ValueError(
                f"the reduced case did not break {predicate} in a fresh process; {not_kept}"
            )
        if predicate not in failures(check(found_events)):
            raise ValueError(
                f"the case as found did not break {predicate} in a fresh process; {not_kept}"
            )
    elif exp is not None and exp.evaluate(found_events).outcome != FAIL:
        raise ValueError(
            f"the case as found did not break {predicate} in a fresh process; {not_kept}"
        )


def check_standard_bundle(
    minimal_path: str,
    manifest_contracts: str,
    contracts_version: str,
    events: list[Event],
    predicate: Predicate,
) -> None:
    """Verify a standard contract bundle's minimal ledger breaks its named predicate."""
    report = check(events)
    if predicate not in failures(report):
        under = f"under {contracts_version}"
        if manifest_contracts != contracts_version:
            under += f", and the bundle was kept under {manifest_contracts}"
        raise ValueError(
            f"{minimal_path} does not break {predicate} {under}: the "
            "bundle does not show the failure it names"
        )


def parse_relations(spec: bool | str | Iterable[str]) -> tuple[str, ...]:
    """Validate and normalize a ``metamorphic=`` option into relation names."""
    from .metamorphic import RELATIONS

    if spec is True:
        return RELATIONS
    if not spec:
        return ()
    rels = (spec,) if isinstance(spec, str) else tuple(spec)
    unknown = sorted(set(rels) - set(RELATIONS))
    if unknown:
        raise ValueError(f"unknown metamorphic relations {unknown}; choose from {list(RELATIONS)}")
    return rels
