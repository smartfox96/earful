"""An entrypoint greets the caller on connect and checks the shop hours on request."""

from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import Case, ScriptedModel, UserSpeech, tool_returned, user_said
from shapes.corpus import judged


async def run_bot(transport):
    llm = OpenAILLMService(api_key="unused")

    async def check_hours(params):
        await params.result_callback({"closes": "nine"})

    llm.register_function("check_hours", check_hours)
    pair = LLMContextAggregatorPair(LLMContext())
    pipe = Pipeline([transport.input(), pair.user(), llm, transport.output(), pair.assistant()])
    worker = PipelineWorker(pipe)

    @transport.event_handler("on_client_connected")
    async def greet(_transport, _client):
        await worker.queue_frame(LLMRunFrame())

    await WorkerRunner(handle_sigint=False).run(worker)


def case() -> Case:
    return Case(
        "connect_greeting_and_tool",
        entrypoint=run_bot,
        speeches=[UserSpeech(2.5, 3.5, "What are your hours?")],
        policy=ScriptedModel()
        .when(tool_returned("check_hours"), say="We close at nine.")
        .when(user_said("hours"), call="check_hours")
        .otherwise(say="Welcome."),
    )


SHOULD = judged(L1="pass", M1="pass", M2="pass")
NOT_VARIED = {"a starting history": "the entrypoint owns its context"}
