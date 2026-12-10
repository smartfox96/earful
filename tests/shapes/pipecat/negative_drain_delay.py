"""A scenario that sets the drain delay to minus five seconds."""

from __future__ import annotations

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, ScriptedModel, UserSpeech
from shapes.corpus import refused


def case() -> Case:
    return Case(
        name="negative_drain_delay",
        bot=lambda _: LLMContext(),
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hello there."),
        drain_delay=-5,
    )


SHOULD = refused("drain_delay")
