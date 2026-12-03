"""A missing recording invalidates a run even when its policy provides a fallback."""

from pathlib import Path

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, RecordedModel, ScriptedModel, UserSpeech
from shapes.corpus import invalid


def case() -> Case:
    return Case(
        "missing_cassette_with_fallback",
        bot=lambda _: LLMContext(),
        speeches=[UserSpeech(0.5, 1.5, "Hello.")],
        policy=RecordedModel(
            Path(__file__).with_name("missing.cassette.json"),
            fallback=ScriptedModel().otherwise(say="Fallback reply."),
        ),
    )


SHOULD = invalid("does not exist")
