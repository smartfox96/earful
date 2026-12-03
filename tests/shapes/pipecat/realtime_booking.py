"""An application books a table through the OpenAI realtime service interface."""

from dataclasses import replace
from typing import cast

from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.runner.types import RunnerArguments
from pipecat.services.llm_service import LLMService
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import Case, ContextPolicy
from shapes.corpus import judged
from shapes.pipecat import booking


async def run_bot(transport: BaseTransport, args: RunnerArguments) -> None:
    llm = OpenAIRealtimeLLMService(api_key="unused")
    pair = LLMContextAggregatorPair(booking.bot(cast(LLMService, llm)))
    pipeline = Pipeline([transport.input(), pair.user(), llm, transport.output(), pair.assistant()])
    await WorkerRunner(handle_sigint=args.handle_sigint).run(PipelineWorker(pipeline))


def case() -> Case:
    return replace(
        booking.case(),
        name="realtime_booking",
        bot=None,
        entrypoint=run_bot,
        context_policy=ContextPolicy(allow_synthetic_turns=True),
    )


SHOULD = judged(A2="pass", A3="pass", M1="pass", M2="pass", L1="pass")
NOT_VARIED = {"a starting history": "the entrypoint owns its context"}
