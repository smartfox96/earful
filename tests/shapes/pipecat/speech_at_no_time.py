"""A scenario with a speech whose start is not a number, as a computed time can become."""

from __future__ import annotations

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, ScriptedModel, UserSpeech
from shapes.corpus import refused


def case() -> Case:
    return Case(
        name="speech_at_no_time",
        bot=lambda _: LLMContext(),
        speeches=[UserSpeech(start=float("nan"), end=1.5, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hello there."),
    )


SHOULD = refused("start")
