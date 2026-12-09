"""Each Pipecat entrypoint shape runs twice in one process on application objects built once,
at import. The two ledgers are the same, and every application object holds after a run the
very values it held before it (tests/twice/pipecat_apps.py)."""

from __future__ import annotations

import pytest

pytest.importorskip("pipecat")

from twice import pipecat_apps
from twice.check import assert_runs_twice_cleanly

from earful.pipecat import run


@pytest.mark.parametrize("shape", ["bot", "entrypoint", "realtime"])
def test_a_second_run_finds_the_pipecat_application_as_the_first_left_it(shape: str) -> None:
    assert_runs_twice_cleanly(run, pipecat_apps.CASES, pipecat_apps.OBJECTS, shape)
