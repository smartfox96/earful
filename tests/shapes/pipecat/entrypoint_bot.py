"""An application launches a cascade pipeline through Pipecat's worker runner."""

from collections.abc import AsyncGenerator

from pipecat.frames.frames import Frame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.runner.types import RunnerArguments
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import STTService
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import Case, ScriptedModel, UserSpeech
from shapes.corpus import judged


class Recognition(STTService):
    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:
        yield None


async def run_bot(transport: BaseTransport, args: RunnerArguments) -> None:
    stt = Recognition(settings=STTSettings(model="restaurant", language=None))
    llm = OpenAILLMService(api_key="unused")
    tts = CartesiaTTSService(api_key="unused", settings=CartesiaTTSService.Settings(voice="host"))
    pair = LLMContextAggregatorPair(LLMContext())
    pipeline = Pipeline(
        [transport.input(), stt, pair.user(), llm, tts, transport.output(), pair.assistant()]
    )
    await WorkerRunner(handle_sigint=args.handle_sigint).run(PipelineWorker(pipeline))


def case() -> Case:
    return Case(
        name="entrypoint_bot",
        entrypoint=run_bot,
        speeches=[UserSpeech(0.5, 1.5, "Hello.")],
        policy=ScriptedModel().otherwise(say="Welcome to the restaurant."),
    )


SHOULD = judged(M1="pass", M2="pass", L1="pass")
NOT_VARIED = {"a starting history": "the entrypoint owns its context"}
