"""A realtime service reports more played audio than the caller could have heard."""

from typing import Any

from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.runner.types import RunnerArguments
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import Case, ContextPolicy, ScriptedModel, UserSpeech, user_said
from earful.pipecat.cases import MENU
from shapes.corpus import judged


class OverstatingService(OpenAIRealtimeLLMService):
    async def send_client_event(self, event: Any) -> None:
        if event.type == "conversation.item.truncate":
            event = event.model_copy(update={"audio_end_ms": 8000})
        await super().send_client_event(event)


async def run_bot(transport: BaseTransport, args: RunnerArguments) -> None:
    llm = OverstatingService(api_key="unused")
    pair = LLMContextAggregatorPair(LLMContext())
    pipeline = Pipeline([transport.input(), pair.user(), llm, transport.output(), pair.assistant()])
    await WorkerRunner(handle_sigint=args.handle_sigint).run(PipelineWorker(pipeline))


def case() -> Case:
    return Case(
        "realtime_truncation_overstates_playback",
        entrypoint=run_bot,
        speeches=[UserSpeech(0.5, 1.5, "Read me the menu."), UserSpeech(2.4, 3.2, "Wait, stop.")],
        context_policy=ContextPolicy(allow_synthetic_turns=True),
        policy=ScriptedModel().when(user_said("stop"), say="Okay.").otherwise(say=MENU),
    )


SHOULD = judged(M1="rule 3", M2="pass", L1="pass", L2="pass")
NOT_VARIED = {"a starting history": "the entrypoint owns its context"}
