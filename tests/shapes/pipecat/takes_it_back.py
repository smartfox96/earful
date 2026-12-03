"""The caller withdraws a question before the bot has an answer to speak."""

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, Reply, ScriptedModel, UserSpeech, user_said
from shapes.corpus import judged


def case() -> Case:
    return Case(
        name="takes_it_back",
        bot=lambda llm: LLMContext(),
        speeches=[
            UserSpeech(0.5, 2.5, "Tell me about the menu."),
            UserSpeech(3.5, 4.5, "Actually never mind.", expects_reply=False),
        ],
        policy=ScriptedModel()
        .when(user_said("never mind"), Reply())
        .otherwise(
            say="Tonight we have soup to start and a tart for dessert.", ttft=1.0, duration=1.1
        ),
        tts_word_timestamps=True,
    )


SHOULD = judged(L1="pass")
