"""Sample seeded combinations and reduce failures found by random search."""

from __future__ import annotations

from random import Random
from typing import TYPE_CHECKING

from .. import case as cases
from ..case import Variable
from ..case_rules import wrong_wait
from ..shrink_diff import nearest
from .runner import Event
from .space import Candidate, SearchSpace, delay_handles, provider_fault_specs

if TYPE_CHECKING:
    from .coverage import Exploration


def check_samples(samples: int) -> None:
    if type(samples) is not int or samples < 0:
        raise ValueError(f"random is a number of samples, 0 for none; got {samples!r}")


def sample_occurrences(
    case: cases.Case,
    events: list[Event],
    kinds: tuple[str, ...],
    fault_kinds: tuple[str, ...],
    wait_us: int,
) -> tuple[list[tuple[str, int, int | None]], list[Variable]]:
    """Fault occurrences and adjustable delays available in this baseline."""
    provider = tuple(
        of
        for of in fault_kinds
        if of in cases.PROVIDER_FAULT_KINDS or of in cases.LIFECYCLE_FAULT_KINDS
    )
    pool = [
        (of, nth, None if wrong_wait(of, 0) else wait_us)
        for nth, allowed in cases.backend_kinds(events, fault_kinds).items()
        for of in allowed
    ]
    pool.extend(provider_fault_specs(case, events, provider))
    delays = list(
        dict.fromkeys(
            h.variable for h in delay_handles(events, (k for k in kinds if k in cases.DELAY_KINDS))
        )
    )
    return pool, delays


def sample_random_candidates(
    case: cases.Case,
    events: list[Event],
    kinds: tuple[str, ...],
    fault_kinds: tuple[str, ...],
    *,
    samples: int,
    wait_us: int,
    delay_limit_us: int,
    speeches: set[int] | None = None,
    moments: set[str] | None = None,
) -> list[Candidate]:
    """Draw reproducible multi-fault and timing combinations from observed occurrences."""
    check_samples(samples)
    if not samples:
        return []
    pool, delays = sample_occurrences(case, events, kinds, fault_kinds, wait_us)
    speech_slots = list(range(len(case["speeches"]))) if speeches is None else sorted(speeches)
    horizon = min(
        delay_limit_us, max(max((e["t_us"] for e in events), default=0) + 1_000_000, 3_000_000)
    )
    seen, found = {cases.canonical(case)}, []
    for idx in range(1, samples + 1):
        rng = Random(f"{case['seed']}:random:{idx}")
        current, labels = _faults(case, pool, rng, wait_us, delay_limit_us)

        def move(variable: Variable, value: int, labels: list[str] = labels) -> None:
            nonlocal current
            if cases.value(current, variable) != value:
                changed = cases.with_value(current, variable, value)
                if changed is not None:
                    current = changed
                    labels.append(str(variable))

        if delays and rng.random() < 0.85:
            for variable in rng.sample(delays, rng.randint(1, min(2, len(delays)))):
                move(variable, rng.randrange(0, min(delay_limit_us, 2_500_000) + 1, 50_000))
        for kind, chance, limit, tick, affected in (
            ("speech.position", 0.7, horizon, 20_000, None),
            ("speech.stt_delay", 0.5, min(delay_limit_us, 1_200_000), 50_000, {"transcript"}),
            ("speech.end", 0.5, horizon, 20_000, {"transcript", "vad_end", "turn_end"}),
        ):
            if (
                speech_slots
                and kind in kinds
                and (moments is None or affected is None or moments & affected)
                and rng.random() < chance
            ):
                move(Variable(kind, rng.choice(speech_slots)), rng.randrange(0, limit + 1, tick))
        if case["speeches"] and cases.HANGUP in kinds and rng.random() < 0.15:
            end = max(s["end_us"] for s in current["speeches"])
            move(Variable(cases.HANGUP, 0), end + rng.randrange(50_000, 1_500_001, 50_000))
        key = cases.canonical(current)
        if key not in seen and not cases.validate(current):
            seen.add(key)
            found.append(
                Candidate(current, None, None, base=f"random #{idx} ({' + '.join(labels)})")
            )
    return found


def _faults(
    case: cases.Case,
    pool: list[tuple[str, int, int | None]],
    rng: Random,
    wait_us: int,
    limit_us: int,
) -> tuple[cases.Case, list[str]]:
    labels: list[str] = []
    if not pool:
        return case, labels
    count = rng.randint(1, min(3, len(pool)))
    shuffled = list(pool)
    rng.shuffle(shuffled)
    space = SearchSpace(limit_us)
    for of, nth, us in shuffled:
        if of in ("backend.timeout", "backend.drop"):
            choices = [c for c in (200_000, 500_000, wait_us, 1_500_000) if space.allows(c)]
            if not choices:
                continue
            us = rng.choice(choices)
        elif us:
            hi = min(limit_us, max(2 * us, 600_000))
            if hi < 50_000:
                continue
            us = rng.randrange(50_000, hi + 1, 50_000)
        if not space.allows(us):
            continue
        changed = cases.with_fault(case, of, nth, us)
        if changed is None:
            continue
        case = changed
        labels.append(f"{of} {nth}")
        if of == "backend.timeout" and us is not None and rng.random() < 0.5:
            variable = Variable("backend.latency", nth)
            drawn = min(limit_us, us + rng.choice((200_000, 800_000)))
            stretched = cases.with_value(case, variable, drawn) if drawn > us else None
            if stretched is not None:
                case = stretched
                labels.append(str(variable))
        count -= 1
        if not count:
            break
    return case, labels


def minimize_random_breaks(case: cases.Case, found: Exploration, *, max_runs: int | None) -> None:
    from ..shrink import shrink

    for predicate in found.predicates():
        if predicate in found.original.failures:
            continue
        breaking = [t.candidate for t in found.breaking(predicate)]
        start = nearest(case, [candidate.case for candidate in breaking])
        if not any(c.case is start and c.base.startswith("random #") for c in breaking):
            continue
        budget = 200 if max_runs is None else max_runs - found.runner.runs
        if budget <= 0:
            break
        with found.runner.counting("reduce"):
            shrunk = shrink(
                start,
                found.runner,
                predicate,
                author=case,
                max_runs=budget,
                delay_limit_us=found.delay_limit_us,
            )
        found.shrunk[predicate] = shrunk
