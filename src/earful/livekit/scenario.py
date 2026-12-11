"""Between a ``Case`` and its data: the LiveKit side of earful.case/1.
Running a case imports and calls the ``module:function`` it names: run only cases you trust."""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

import livekit.agents as lk
from livekit import rtc

from ..scripted import scenario as shared
from ..scripted.case import app_error_patterns
from ..scripted.scenario import INLINE, ScenarioBase, fingerprint, importable, pool, resolve
from .harness import Case, run_case

# Setting name -> the Case field that holds it, in seconds.
_TIMES = {
    "seconds_per_letter_us": "seconds_per_letter",
    "tts_ttfb_us": "tts_ttfb",
    "vad_min_speech_us": "vad_min_speech",
    "vad_min_silence_us": "vad_min_silence",
    "min_interruption_duration_us": "min_interruption_duration",
    "false_interruption_timeout_us": "false_interruption_timeout",
    "min_endpointing_delay_us": "min_endpointing_delay",
    "max_endpointing_delay_us": "max_endpointing_delay",
    "drain_delay_us": "drain_delay",
    "drain_timeout_us": "drain_timeout",
}
# Setting name -> the Case field that holds it as it is, and the kind of value it takes.
_PLAIN: dict[str, tuple[str, type]] = {
    "allow_daemon_threads": ("allow_daemon_threads", bool),
    "allow_app_errors": ("allow_app_errors", tuple),
    "backend_mode": ("backend_mode", str),
    "sink_can_pause": ("sink_can_pause", bool),
    "tts_synthesis_rate": ("tts_synthesis_rate", float),
}

SETTINGS = (*_TIMES, *_PLAIN)

Source = "str | Case | Callable[[], Case] | Scenario"


def _copied(case: Case) -> Case:
    return dataclasses.replace(
        case,
        speeches=list(case.speeches),
        intents=list(case.intents),
        effects=dict(case.effects),
        http=list(case.http),
        allow_app_errors=app_error_patterns(case.allow_app_errors),
        contracts=copy.deepcopy(case.contracts),
        delays=list(case.delays),
        faults=list(case.faults),
        session_kwargs=dict(case.session_kwargs),
        participant_attributes=dict(case.participant_attributes),
    )


@dataclass(frozen=True)
class Scenario(ScenarioBase[Case]):
    """A LiveKit scenario's code: what builds its ``Case``, and its name if it has one."""

    _case_type: ClassVar[type[Case]] = Case
    _times: ClassVar[dict[str, str]] = _TIMES
    _plain: ClassVar[dict[str, tuple[str, type]]] = _PLAIN

    @classmethod
    def _copy_case(cls, case: Case) -> Case:
        return _copied(case)

    @classmethod
    def run_events(cls, case: Case, seed: int) -> list[dict[str, Any]]:
        return run_case(case, seed=seed, require_valid=False).ledger.events


def describe(case: Case, scenario: str, seed: int = 0) -> dict[str, Any]:
    return shared.describe(case, scenario, seed, _TIMES, _PLAIN, Scenario.run_events)


def default(scenario: str, seed: int = 0) -> dict[str, Any]:
    """The scenario as its author wrote it."""
    return describe(resolve(scenario)(), scenario, seed)


def build(data: dict[str, Any], make: Callable[[], Case] | None = None) -> Case:
    return shared.build(data, make, Case, _TIMES, _PLAIN)


def run(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Run the case ``data`` describes and return its ledger, valid evidence or not.
    Raises ``ValueError`` if the case is refused before it runs."""
    return run_case(build(data), seed=data["seed"], require_valid=False).ledger.events


def environment() -> dict[str, str]:
    return shared.environment({"livekit-agents": lk.__version__, "livekit": rtc.__version__})


__all__ = [
    "INLINE",
    "SETTINGS",
    "Scenario",
    "Source",
    "build",
    "default",
    "describe",
    "environment",
    "fingerprint",
    "importable",
    "pool",
    "resolve",
    "run",
]
