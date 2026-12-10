"""An agent whose model takes four seconds over each call and then says nothing, so the
user's question is never answered."""

from __future__ import annotations

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, Delay, Reply, ScriptedModel, UserSpeech
from shapes.corpus import judged


def case() -> Case:
    return Case(
        name="says_nothing_slowly",
        bot=lambda _: LLMContext(),
        speeches=[UserSpeech(start=0.5, end=2.5, transcript="Tell me about the menu.")],
        policy=ScriptedModel().otherwise(Reply()),
        delays=[Delay("llm.duration", 1, 4.0)],
    )


SHOULD = judged(L1="fail")
