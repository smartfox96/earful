"""A bot with interruptions disabled finishes even when the caller speaks over it."""

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.turns.user_start.vad_user_turn_start_strategy import VADUserTurnStartStrategy
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies

from earful.pipecat import Case, ScriptedModel, UserSpeech, user_said
from earful.scripted.reference_cases import LONG_REPLY
from shapes.corpus import judged


def pipeline(ends):
    turns = UserTurnStrategies(
        start=[VADUserTurnStartStrategy(enable_interruptions=False)],
        stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.6)],
    )
    pair = LLMContextAggregatorPair(
        ends.context, user_params=LLMUserAggregatorParams(user_turn_strategies=turns)
    )
    return [ends.input, ends.stt, pair.user(), ends.llm, ends.tts, ends.output, pair.assistant()]


def case() -> Case:
    return Case(
        name="talks_through_the_user",
        bot=lambda llm: LLMContext(),
        pipeline=pipeline,
        speeches=[
            UserSpeech(0.5, 2.5, "Tell me about the menu."),
            UserSpeech(5, 6, "Stop.", expects_reply=False),
        ],
        policy=ScriptedModel().when(user_said("menu"), say=LONG_REPLY).otherwise(say="Okay."),
        contracts={"L2": {"interruptions_allowed": False}},
        tts_word_timestamps=True,
    )


SHOULD = judged(L1="pass")
