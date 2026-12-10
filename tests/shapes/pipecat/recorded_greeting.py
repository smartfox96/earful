"""The bot answers a greeting from a recorded model cassette."""

from pathlib import Path

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, RecordedModel, UserSpeech
from shapes.corpus import judged


def case() -> Case:
    return Case(
        "recorded_greeting",
        lambda _: LLMContext(),
        [UserSpeech(0.5, 1.5, "Hello.")],
        RecordedModel(Path(__file__).with_suffix(".cassette.json")),
    )


SHOULD = judged(L1="pass", M1="pass")
NOT_VARIED = {"a starting history": "the cassette records only the empty starting history"}
