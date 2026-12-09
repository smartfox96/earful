"""Each LiveKit entrypoint shape runs twice in one process on application objects built once,
at import. The two ledgers are the same, and every application object holds after a run the
very values it held before it (tests/twice/livekit_apps.py)."""

from __future__ import annotations

import pytest

pytest.importorskip("livekit.agents")

from twice import livekit_apps
from twice.check import assert_runs_twice_cleanly

from earful.livekit import run


@pytest.mark.parametrize("shape", ["agent", "entrypoint", "realtime"])
def test_a_second_run_finds_the_livekit_application_as_the_first_left_it(shape: str) -> None:
    assert_runs_twice_cleanly(run, livekit_apps.CASES, livekit_apps.OBJECTS, shape)
