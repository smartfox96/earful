"""Construct fault-injected candidate cases from a baseline ledger."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .. import case as cases
from ..case import Variable
from ..case_rules import wrong_wait
from .runner import Event
from .space import provider_fault_specs


@dataclass(frozen=True)
class Faulted:
    """A case with a fault added to one occurrence of its run."""

    label: str  # what was added, such as "backend.timeout 1, commit first"
    nth: int  # the occurrence
    case: cases.Case
    as_written: bool = False  # a timeout whose write keeps the latency the run gave it
    backend: bool = True


def faulted_versions(
    case: cases.Case, events: list[Event], kinds: Iterable[str], wait_us: int, after: int = 0
) -> list[Faulted]:
    """``case`` with each of ``kinds`` added to each matching occurrence in ``events``."""
    out: list[Faulted] = []
    kinds = tuple(kinds)
    provider_kinds = tuple(k for k in kinds if not k.startswith("backend."))
    allowed = cases.backend_kinds(events, kinds)
    for request in (e["data"] for e in events if e["kind"] == "effect.requested"):
        nth, latency = request["request"], request["latency_us"]
        for of in allowed[nth] if nth > after else ():
            with_one = cases.with_fault(case, of, nth, None if wrong_wait(of, 0) else wait_us)
            if with_one is None:
                continue  # the write already has a fault
            if of != "backend.timeout":
                out.append(Faulted(f"{of} {nth}", nth, with_one))
            elif latency < wait_us:
                slower = cases.with_value(
                    with_one, Variable("backend.latency", nth), wait_us + 1_000_000
                )
                out.append(Faulted(f"{of} {nth}, commit first", nth, with_one, as_written=True))
                out += [Faulted(f"{of} {nth}, commit later", nth, slower)] if slower else []
            else:
                patient = cases.with_value(with_one, Variable(cases.WAIT, nth), latency + 1_000_000)
                out.append(Faulted(f"{of} {nth}, commit later", nth, with_one, as_written=True))
                out += [Faulted(f"{of} {nth}, commit first", nth, patient)] if patient else []
    if after == 0 and provider_kinds:
        for of, nth, us in provider_fault_specs(case, events, provider_kinds):
            with_one = cases.with_fault(case, of, nth, us)
            if with_one is not None:
                out.append(Faulted(f"{of} {nth}", nth, with_one, backend=False))
    return out


__all__ = ["Faulted", "faulted_versions"]
