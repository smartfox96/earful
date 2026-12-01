"""What it means for two runs to fail the same way: the same contract and rule, such as
``L2/rule b``. The instance is left out, since searching and shrinking renumber speeches."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .checker import FAIL, UNOBSERVABLE, Report
from .checker.report import CODES, LOST, parse_rule
from .outcome import reports_outcome

if TYPE_CHECKING:
    from .temporal import Expectation


@dataclass(frozen=True, eq=False)
class Predicate:
    """A contract rule that a run breaks."""

    contract: str
    rule: str

    def _key(self) -> tuple[str, str]:
        return (self.contract, self.rule)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Predicate) and self._key() == other._key()

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Predicate):
            return NotImplemented
        return self._key() < other._key()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Predicate):
            return NotImplemented
        return self._key() <= other._key()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Predicate):
            return NotImplemented
        return self._key() > other._key()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Predicate):
            return NotImplemented
        return self._key() >= other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    @property
    def lost(self) -> bool:
        return CODES.get(self.rule) == LOST

    def holds(self, report: Report) -> bool:
        """Whether ``report`` has a failed verdict of this contract that names this rule."""
        return self in failures(report)

    def __str__(self) -> str:
        return f"{self.contract}/{self.rule}"

    @classmethod
    def parse(cls, text: str) -> Predicate:
        """Raises ``ValueError`` for a rule no contract has."""
        if text.startswith("expect/") and len(text) > len("expect/"):
            return cls("expect", text[len("expect/") :])
        if text.startswith("METAMORPHIC/") and len(text) > len("METAMORPHIC/"):
            return cls("METAMORPHIC", text[len("METAMORPHIC/") :])
        return cls(*parse_rule(text))


class ExpectationPredicate(Predicate):
    """A custom temporal ``Expectation`` usable anywhere a built-in ``Predicate`` is accepted."""

    expectation: Expectation

    def __init__(self, expectation: Expectation) -> None:
        object.__setattr__(self, "contract", "expect")
        object.__setattr__(self, "rule", expectation.name)
        object.__setattr__(self, "expectation", expectation)

    def holds_events(self, events: Sequence[dict[str, Any]]) -> bool:
        """Whether ``events`` violates this expectation."""
        return self.expectation.evaluate(events).outcome == FAIL


def failures(report: Report) -> set[Predicate]:
    """Every contract rule ``report`` says was broken, and every code of evidence it lost,
    which a run fails on as on a rule. Empty for an invalid run."""
    outcome = reports_outcome((report,), set(), [])
    return {Predicate.parse(name) for name in (*outcome.broken, *outcome.lost)}


def details_of(report: Report, predicate: Predicate) -> tuple[str, ...]:
    """What each finding by which ``report`` breaks ``predicate`` says, for a rule or a code
    of evidence lost."""
    result = report.results.get(predicate.contract)
    return tuple(
        finding.detail
        for verdict in (result.verdicts if result is not None else ())
        if verdict.outcome in (FAIL, UNOBSERVABLE)
        for finding in verdict.findings
        if predicate.rule in (finding.rule, finding.code)
    )


__all__ = ["ExpectationPredicate", "Predicate", "details_of", "failures"]
