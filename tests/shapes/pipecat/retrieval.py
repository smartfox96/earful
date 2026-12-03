"""A processor places a retrieved account balance into the model's context."""

from pipecat.frames.frames import Frame, LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext, LLMStandardMessage
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from earful.pipecat import Case, ContextPolicy, ScriptedModel, UserSpeech
from shapes.corpus import judged
from shapes.pipecat.greets_with_a_user_message import pipeline as application_pipeline

BALANCE: LLMStandardMessage = {
    "role": "system",
    "content": "Account lookup: the balance is twenty dollars.",
}


class AccountLookup(FrameProcessor):
    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            frame.context.add_message(BALANCE)
        await self.push_frame(frame, direction)


def pipeline(ends):
    processors = application_pipeline(ends)
    return [*processors[:2], processors[3], AccountLookup(), *processors[4:]]


def case() -> Case:
    return Case(
        name="retrieval",
        bot=lambda llm: LLMContext(),
        speeches=[UserSpeech(0.5, 1.5, "What is my balance?")],
        policy=ScriptedModel()
        .when(
            lambda context: any(item.get("text") == BALANCE["content"] for item in context.items),
            say="Your balance is twenty dollars.",
        )
        .otherwise(say="I could not find the balance."),
        pipeline=pipeline,
        context_policy=ContextPolicy(allow_system_injections=True),
    )


SHOULD = judged(M1="pass", M2="pass", L1="pass")
