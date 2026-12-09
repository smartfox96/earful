"""Shared helpers, exit codes, and input loaders for ``earful`` subcommands."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import sysconfig
import traceback
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from .. import _adapters
from ..core import case as cases
from ..core.checker import Report
from ..core.checker.report import allowed, required
from ..core.ledger import read_jsonl
from ..core.outcome import reports_outcome
from ..core.predicate import Predicate
from ..core.search import CaseRefused
from ..scripted import patches

OK, BROKEN, REFUSED, NO_VERDICT, INTERNAL = 0, 1, 2, 3, 4
_PACKAGE = Path(__file__).resolve().parents[1]
# The standard library and the installed packages: code there is not the scenario's.
_INSTALLED = tuple(
    {
        Path(sysconfig.get_path(name)).resolve()
        for name in ("stdlib", "platstdlib", "purelib", "platlib")
    }
)

# What the directory of a kept bundle begins with, for each framework.
_SHORT = {"livekit-agents": "lk", "pipecat-ai": "pc"}


class Refused(Exception):
    """The command cannot be carried out as asked. Its text is what the user is told."""

    earful_mark = "refused"


def _scenario_path() -> None:
    # The installed script would not otherwise find a scenario's module in this directory.
    here = os.getcwd()
    if here not in sys.path:
        patches.insert(sys.path, 0, here)


def _outside(exc: BaseException) -> str | None:
    """Where code that is not Earful's raised ``exc``, as ``file, line N``, or None."""
    if isinstance(exc, SyntaxError):
        return f"{Path(exc.filename or '?').name}, line {exc.lineno}"
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames or Path(frames[-1].filename).resolve().is_relative_to(_PACKAGE):
        return None
    return f"{Path(frames[-1].filename).name}, line {frames[-1].lineno}"


def _scenario(reference: str) -> tuple[Any, Any]:
    """The adapter and the scenario ``reference`` names, with its first case built."""
    try:
        return _adapters.select(reference)
    except (CaseRefused, ImportError):
        raise
    except Exception as exc:
        # The module and its function are the author's code. Earful's own crash is raised.
        where = _outside(exc)
        if where is None:
            raise
        said = exc.msg if isinstance(exc, SyntaxError) else str(exc)
        raise Refused(
            f"scenario {reference!r} could not be built: {type(exc).__name__}: {said} ({where})"
        ) from exc


def _in_the_scenario(exc: BaseException) -> str | None:
    """The innermost line of the scenario's own code under ``exc``, unless Earful raised it."""
    if isinstance(exc, SyntaxError):
        return f"{Path(exc.filename or '?').name}, line {exc.lineno}"
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames or Path(frames[-1].filename).resolve().is_relative_to(_PACKAGE):
        return None
    for frame in reversed(frames):
        path = Path(frame.filename).resolve()
        ours = frame.filename.startswith("<") or path.is_relative_to(_PACKAGE)
        if not ours and not any(path.is_relative_to(home) for home in _INSTALLED):
            return f"{path.name}, line {frame.lineno}"
    return None


@contextlib.contextmanager
def _running(reference: str) -> Iterator[None]:
    """A crash of the scenario's own code during a run is a refusal. Any other is raised."""
    try:
        yield
    except Exception as exc:
        where = _in_the_scenario(exc)
        if where is None:
            raise
        raise Refused(
            f"scenario {reference!r} could not be run: {type(exc).__name__}: {exc} ({where})"
        ) from exc


def _ledger(path: Path) -> list[dict[str, Any]]:
    try:
        events = read_jsonl(path)
    except OSError as exc:
        raise Refused(f"cannot read {path}: {exc.strerror}") from exc
    except ValueError as exc:  # not JSON, or not ASCII
        raise Refused(f"{path} is not a ledger file: {exc}") from exc
    if not all(isinstance(event, dict) for event in events):
        raise Refused(f"{path} is not a ledger file: a line is not a JSON object")
    if any(not isinstance(event.get("schema"), str) for event in events):
        raise Refused(f"{path} is not a ledger file: schema must be a string")
    return events


def _case(path: Path | None) -> cases.Case | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text())
    except OSError as exc:
        raise Refused(f"cannot read {path}: {exc.strerror}") from exc
    except ValueError as exc:
        raise Refused(f"{path} is not a case file: {exc}") from exc
    errors = cases.validate(data)
    if errors:
        raise Refused(f"{path} is not an earful.case/1 document: " + "; ".join(errors))
    return dict(data)


def _status(reports: Sequence[Report], allow: set[str], require: list[str]) -> int:
    return reports_outcome(reports, allow, require).status


def _asked(args: argparse.Namespace) -> tuple[set[str], list[str]]:
    """What ``--allow`` and ``--require`` name, checked before anything runs."""
    return allowed(args.allow or ()), required(args.require or ())


def _required(report: Report, require: list[str]) -> list[str]:
    return [f"required   {contract} {why}" for contract, why in report.unjudged(require).items()]


def _in_us(**given_ms: int | None) -> dict[str, int]:
    """The options given in milliseconds, in microseconds; those left out are not passed."""
    return {name: ms * 1000 for name, ms in given_ms.items() if ms is not None}


def _bundle_name(framework: dict[str, str], function: str, predicate: Predicate) -> str:
    rule = f"{predicate.contract}-{predicate.rule}".replace(" ", "-")
    return f"{_SHORT[framework['name']]}-{framework['version']}.{function}.{rule}"
