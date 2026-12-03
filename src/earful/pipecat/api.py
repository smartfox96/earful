"""What a test calls: run a scenario, search it, keep a failure, replay one."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

from loguru import logger

from ..core import case as cases
from ..scripted.api import AdapterAPI, WorkersUnavailable, function
from . import scenario
from .harness import Case, RunResult, run_case

_quiet = 0  # searches under way in this process


@contextlib.contextmanager
def _quiet_framework() -> Iterator[None]:
    # A search makes hundreds of runs, and Pipecat logs every frame it handles.
    global _quiet
    _quiet += 1
    logger.disable("pipecat")
    try:
        yield
    finally:
        _quiet -= 1
        if not _quiet:
            logger.enable("pipecat")


# At module level so that it can be sent to a worker process.
def _run_quietly(data: cases.Case) -> list[dict[str, Any]]:
    with _quiet_framework():
        return scenario.run(data)


_api = AdapterAPI[Case, RunResult](scenario, run_case, _run_quietly, _quiet_framework)
run = function(_api.run, __name__)
explore = function(_api.explore, __name__)
metamorphic = function(_api.metamorphic, __name__)
diff = function(_api.diff, __name__)
cross_check = function(_api.cross_check, __name__)
keep = function(_api.keep, __name__)
record = function(_api.record, __name__)
replay = function(_api.replay, __name__)

__all__ = [
    "WorkersUnavailable",
    "cross_check",
    "diff",
    "explore",
    "keep",
    "metamorphic",
    "record",
    "replay",
    "run",
]
