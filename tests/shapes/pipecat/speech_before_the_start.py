"""A scenario with a speech that starts a second before the run does."""

from __future__ import annotations

from invariants import SHIFTED
from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, ScriptedModel, UserSpeech
from shapes.corpus import refused


def case() -> Case:
    return Case(
        name="speech_before_the_start",
        bot=lambda _: LLMContext(),
        speeches=[UserSpeech(start=-1.0, end=0.5, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hello there."),
    )


SHOULD = refused("-1.0")
NOT_VARIED = {SHIFTED: "the shift gives the speech a start the run can have: another case"}
