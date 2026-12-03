"""A bot that limits each model request to the latest exchange and current turn."""

from pipecat.frames.frames import Frame, LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from earful.pipecat import Case, ContextPolicy, ScriptedModel, UserSpeech, user_said
from shapes.corpus import judged
from shapes.pipecat.greets_with_a_user_message import pipeline as application_pipeline


class Window(FrameProcessor):
    def __init__(self, model: FrameProcessor) -> None:
        super().__init__()
        self.model = model

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if not isinstance(frame, LLMContextFrame):
            await self.push_frame(frame, direction)
            return
        # The aggregator's context holds the whole conversation between calls.
        context = frame.context
        messages = list(context.get_messages())
        context.set_messages(messages[-3:])
        try:
            await self.model.process_frame(frame, direction)
        finally:
            context.set_messages([*messages[:-3], *context.get_messages()])


def pipeline(ends):
    processors = application_pipeline(ends)
    return [*processors[:2], processors[3], Window(ends.llm), *processors[4:]]


def case() -> Case:
    return Case(
        name="windowed_context",
        bot=lambda llm: LLMContext(),
        speeches=[
            UserSpeech(0.5, 1.5, "One."),
            UserSpeech(5, 6, "Two."),
            UserSpeech(9.5, 10.5, "Three."),
        ],
        policy=ScriptedModel()
        .when(user_said("Three"), say="Third answer.")
        .when(user_said("Two"), say="Second answer.")
        .otherwise(say="First answer."),
        pipeline=pipeline,
        context_policy=ContextPolicy(window="sliding", min_kept_turns=1),
    )


SHOULD = judged(M1="pass", M2="pass", L1="pass")
