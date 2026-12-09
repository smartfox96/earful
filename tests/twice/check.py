"""Shared helper for running an entrypoint shape twice on module-level application objects."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

# Set by the application's own ``Pipeline(...)``, which links each processor it is given.
LINKS = frozenset({"_prev", "_next"})


def _parts(obj: object) -> dict[Any, object]:
    """What a shallow snapshot holds: a list's items, a dict's values, an object's attributes."""
    if isinstance(obj, list):
        return dict(enumerate(obj))
    if isinstance(obj, dict):
        return dict(obj)
    return {name: value for name, value in vars(obj).items() if name not in LINKS}


def _changes(objects: dict[str, object], before: dict[str, dict[Any, object]]) -> list[str]:
    found = []
    for name, obj in objects.items():
        now, then = _parts(obj), before[name]
        found += [f"{name}: {key!r} added" for key in now.keys() - then.keys()]
        found += [f"{name}: {key!r} removed" for key in then.keys() - now.keys()]
        found += [
            f"{name}: {key!r} is another object"
            for key in now.keys() & then.keys()
            if now[key] is not then[key]
        ]
    return found


def assert_runs_twice_cleanly(
    run: Callable[[Any], Any],
    cases: dict[str, Any],
    objects: dict[str, object],
    shape: str,
) -> None:
    """Run ``shape`` twice in one process and verify identical hashes and untouched app objects."""
    before = {name: _parts(obj) for name, obj in objects.items()}
    first = run(cases[shape])
    assert _changes(objects, before) == []
    second = run(cases[shape])
    assert second.hash == first.hash
    assert _changes(objects, before) == []
