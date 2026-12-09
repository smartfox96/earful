"""What Earful does with each setting an application makes: it carries the setting over to
its scripted party, overrides it and says so in the run's header, or refuses the case. Each
adapter keeps one table of the settings it meets, with one of these outcomes each."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

CARRIED = "carried over"
OVERRIDDEN = "overridden, in the header"
REFUSED = "refused"


@dataclass(frozen=True)
class Setting:
    """One row of an adapter's table: where the application makes the setting, what Earful
    does with it, and the header key or refusal that shows it."""

    name: str
    outcome: str
    shown_as: str


@dataclass(frozen=True)
class Replaced:
    """An application object or setting that Earful replaced for a run. The header's
    ``substituted`` is built from these, so it names only what was replaced."""

    where: str  # the key in the header's ``substituted``
    what: str  # what the application had there


def substituted(replaced: Iterable[Replaced]) -> dict[str, str]:
    """The header's ``substituted``: each place once, with the last object replaced there."""
    return {one.where: one.what for one in replaced}


def outcomes(table: Iterable[Setting]) -> dict[str, str]:
    """Each setting of a table with its outcome."""
    return {row.name: row.outcome for row in table}


__all__ = ["CARRIED", "OVERRIDDEN", "REFUSED", "Replaced", "Setting", "outcomes", "substituted"]
