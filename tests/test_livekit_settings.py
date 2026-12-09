"""Each row of the LiveKit adapter's table of application settings, shown on an entrypoint:
the setting is carried over, overridden and named in the header, or the case is refused."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

from earful.livekit import Case, ScriptedModel, Turn, UserSpeech, run_case
from earful.livekit.cases import _BookingRealtimeModel
from earful.livekit.settings import SETTINGS
from earful.scripted.settings import CARRIED, OVERRIDDEN, REFUSED

SAY = ScriptedModel().otherwise(say="Welcome.")


def _case(entrypoint: Any, **options: Any) -> Case:
    speeches: list[UserSpeech | Turn] = [
        UserSpeech(0.5, 1.5, "Hello."),
        UserSpeech(4.0, 5.0, "Again."),
    ]
    return Case(name="setting", entrypoint=entrypoint, speeches=speeches, policy=SAY, **options)


def _scenario(entrypoint: Any) -> tuple[Any, dict[str, Any]]:
    result = run_case(_case(entrypoint), require_valid=False)
    return result, result.events[0]["data"]["scenario"]


def _session(**options: Any) -> Any:
    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(**options)
        await session.start(agent=lk.Agent(instructions="hi"), room=ctx.room)

    return entrypoint


def test_a_realtime_sessions_turn_handling_is_carried_over():
    handling = {"interruption": {"min_duration": 1.2}}
    _, scenario = _scenario(_session(llm=_BookingRealtimeModel(), turn_handling=handling))
    assert scenario["session"]["min_interruption_duration_us"] == 1_200_000


def test_an_interruption_mode_other_than_vad_is_named():
    handling = {"interruption": {"mode": "adaptive"}}
    _, scenario = _scenario(_session(llm="openai/gpt-4o-mini", turn_handling=handling))
    assert scenario["substituted"]["interruption.mode"] == "adaptive"


def test_the_application_sessions_switches_are_in_the_header():
    entrypoint = _session(
        llm="openai/gpt-4o-mini", allow_interruptions=False, preemptive_generation=False
    )
    _, scenario = _scenario(entrypoint)
    assert scenario["session"]["extra_options"] == {
        "allow_interruptions": False,
        "preemptive_generation": False,
    }


@pytest.mark.parametrize(
    "options",
    [{"session_kwargs": {"max_tool_steps": 1}}, {"allow_interruptions": False}],
)
def test_session_options_given_to_the_case_with_an_entrypoint_are_refused(options):
    with pytest.raises(ValueError, match="an entrypoint builds its own AgentSession"):
        _case(_session(llm="openai/gpt-4o-mini"), **options).check()


class _Detector:
    calls = 0

    @property
    def model(self) -> str:
        return "multilingual-eou"

    @property
    def provider(self) -> str:
        return "livekit"

    async def unlikely_threshold(self, language: Any = None) -> float:
        return 0.5

    async def supports_language(self, language: Any = None) -> bool:
        return True

    async def predict_end_of_turn(self, chat_ctx: Any, *, timeout: Any = None) -> float:
        _Detector.calls += 1
        return 1.0


def test_a_turn_detector_set_during_the_run_is_replaced_and_named():
    class Sets(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="x")

        async def on_enter(self) -> None:
            self.session.update_options(turn_detection=_Detector())

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(llm="openai/gpt-4o-mini")
        await session.start(agent=Sets(), room=ctx.room)

    result, _ = _scenario(entrypoint)
    changed = [e["data"] for e in result.events if e["kind"] == "app.config_changed"]
    assert changed[0]["substituted"]["turn_detection"].endswith("_Detector(multilingual-eou)")
    assert _Detector.calls == 0


SHOWN = {
    "a realtime session's turn_handling, but its turn detection and interruption mode": (
        test_a_realtime_sessions_turn_handling_is_carried_over
    ),
    "an interruption mode other than 'vad'": test_an_interruption_mode_other_than_vad_is_named,
    "endpointing, interruption timing, allow_interruptions and preemptive_generation": (
        test_the_application_sessions_switches_are_in_the_header
    ),
    "Case session_kwargs, allow_interruptions or preemptive_generation with entrypoint=": (
        test_session_options_given_to_the_case_with_an_entrypoint_are_refused
    ),
    "a turn detector set with update_options during the run": (
        test_a_turn_detector_set_during_the_run_is_replaced_and_named
    ),
}
# Rows shown by tests that were there before the table.
ELSEWHERE = {
    "an AgentSession's stt, llm, tts or vad": "test_livekit_entrypoint.py",
    "an Agent's own stt, llm, tts or vad": "test_livekit_entrypoint.py",
    "a turn detector model": "test_livekit_entrypoint.py",
    "turn_detection='manual'": "test_livekit_options.py",
    "a tool that awaits session.aclose()": "shapes/livekit/hangs_up_with_aclose.py",
}


def test_every_row_of_the_table_is_shown_and_has_an_outcome():
    assert {row.name for row in SETTINGS} == SHOWN.keys() | ELSEWHERE.keys()
    assert {row.outcome for row in SETTINGS} == {CARRIED, OVERRIDDEN, REFUSED}
