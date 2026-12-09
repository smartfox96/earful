"""Construct fault-injected candidate cases from a baseline ledger."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .. import case as cases
from ..case import Variable
from ..case_rules import wrong_wait
from .runner import Event
from .space import DELAY_LIMIT_US, SearchSpace, provider_fault_specs


@dataclass(frozen=True)
class Faulted:
    """A case with a fault added to one occurrence of its run."""

    label: str  # what was added, such as "backend.timeout 1, commit first"
    nth: int  # the occurrence
    case: cases.Case
    as_written: bool = False  # a timeout whose write keeps the latency the run gave it
    backend: bool = True


def faulted_versions(
    case: cases.Case,
    events: list[Event],
    kinds: Iterable[str],
    wait_us: int,
    after: int = 0,
    *,
    delay_limit_us: int = DELAY_LIMIT_US,
    not_built: list[str] | None = None,
) -> list[Faulted]:
    """``case`` with each of ``kinds`` added to each matching occurrence in ``events``."""
    out: list[Faulted] = []
    space = SearchSpace(delay_limit_us)
    kinds = tuple(kinds)
    provider_kinds = tuple(k for k in kinds if not k.startswith("backend."))
    allowed = cases.backend_kinds(events, kinds)
    for request in (e["data"] for e in events if e["kind"] == "effect.requested"):
        nth, latency = request["request"], request["latency_us"]
        for of in allowed[nth] if nth > after else ():
            wait = None if wrong_wait(of, 0) else wait_us
            try:
                space.check(wait, f"{of} {nth} wait")
            except ValueError as exc:
                if not_built is not None:
                    not_built.append(str(exc))
                continue
            with_one = cases.with_fault(case, of, nth, wait)
            if with_one is None:
                continue  # the write already has a fault
            if of != "backend.timeout":
                out.append(Faulted(f"{of} {nth}", nth, with_one))
            elif latency < wait_us:
                out.append(Faulted(f"{of} {nth}, commit first", nth, with_one, as_written=True))
                slow_us = wait_us + 1_000_000
                try:
                    space.check(slow_us, f"{of} {nth}, commit later latency")
                except ValueError as exc:
                    if not_built is not None:
                        not_built.append(str(exc))
                else:
                    slower = cases.with_value(with_one, Variable("backend.latency", nth), slow_us)
                    out += [Faulted(f"{of} {nth}, commit later", nth, slower)] if slower else []
            else:
                out.append(Faulted(f"{of} {nth}, commit later", nth, with_one, as_written=True))
                patient_us = latency + 1_000_000
                try:
                    space.check(patient_us, f"{of} {nth}, commit first wait")
                except ValueError as exc:
                    if not_built is not None:
                        not_built.append(str(exc))
                else:
                    patient = cases.with_value(with_one, Variable(cases.WAIT, nth), patient_us)
                    out += [Faulted(f"{of} {nth}, commit first", nth, patient)] if patient else []
    if after == 0 and provider_kinds:
        for of, nth, us in provider_fault_specs(case, events, provider_kinds):
            try:
                space.check(us, f"{of} {nth}")
            except ValueError as exc:
                if not_built is not None:
                    not_built.append(str(exc))
                continue
            with_one = cases.with_fault(case, of, nth, us)
            if with_one is not None:
                out.append(Faulted(f"{of} {nth}", nth, with_one, backend=False))
    return out


def variant_faults(
    source_case: cases.Case,
    variant: cases.Case,
    produced: list[Event],
    wait_us: int,
    *,
    delay_limit_us: int = DELAY_LIMIT_US,
    not_built: list[str] | None = None,
) -> list[Faulted]:
    """Place faults of the kinds declared in ``source_case`` onto ``variant``'s unfaulted run."""
    orig_kinds = tuple(dict.fromkeys(f["of"] for f in source_case["faults"]))
    if not orig_kinds:
        return []
    return faulted_versions(
        variant,
        produced,
        orig_kinds,
        wait_us,
        delay_limit_us=delay_limit_us,
        not_built=not_built,
    )


__all__ = ["Faulted", "faulted_versions", "variant_faults"]
