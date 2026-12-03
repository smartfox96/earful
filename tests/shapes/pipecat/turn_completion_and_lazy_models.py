"""A restaurant worker filters incomplete turns and validates a guest arrival at startup."""

import asyncio
import datetime

from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.services.llm_service import LLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner
from pydantic import BaseModel

from earful.pipecat import Case, ScriptedModel, UserSpeech
from shapes.corpus import judged


async def run_bot(transport: BaseTransport, args: RunnerArguments) -> None:
    class Arrival(BaseModel):
        at: datetime.datetime
        day: datetime.date

    day = await asyncio.to_thread(datetime.date.today)
    arrival = Arrival(at=datetime.datetime.now(datetime.timezone.utc), day=day)
    assert arrival.at.date() == arrival.day
    pair = LLMContextAggregatorPair(
        LLMContext(), user_params=LLMUserAggregatorParams(filter_incomplete_user_turns=True)
    )
    pipeline = Pipeline(
        [transport.input(), pair.user(), LLMService(), transport.output(), pair.assistant()]
    )
    await WorkerRunner(handle_sigint=args.handle_sigint).run(PipelineWorker(pipeline))


def case() -> Case:
    return Case(
        name="turn_completion_and_lazy_models",
        entrypoint=run_bot,
        speeches=[UserSpeech(0.5, 1.5, "Hello.")],
        policy=ScriptedModel().otherwise(say="Welcome to the restaurant."),
    )


SHOULD = judged(M1="pass", M2="pass", L1="pass")
NOT_VARIED = {"a starting history": "the entrypoint builds its own context"}
