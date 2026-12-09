"""An HTTP booking reads the response stream and retries a committed write by key."""

import json

import aiohttp
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.runner.types import RunnerArguments
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.services.openai.tts import OpenAITTSService
from pipecat.transports.base_transport import BaseTransport
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import Case, Fault, HttpRoute, ScriptedModel, UserSpeech, tool_succeeded
from shapes.corpus import judged

URL = "https://bistro.example/bookings"


def booking_case(name: str, *, bypass: bool = False) -> Case:
    async def run_bot(transport: BaseTransport, args: RunnerArguments) -> None:
        stt = OpenAISTTService(api_key="unused")
        llm = OpenAILLMService(api_key="unused")
        tts = OpenAITTSService(api_key="unused")
        bookings: list[str] = []

        async def book(params: FunctionCallParams) -> None:
            if bypass:
                bookings.append("R1")
                await params.result_callback(bookings[-1])
                return
            async with (
                aiohttp.ClientSession() as client,
                client.post(URL, headers={"Idempotency-Key": "table"}) as response,
            ):
                response.raise_for_status()
                receipt = json.loads(await response.content.read())["receipt"]
            await params.result_callback(receipt)

        llm.register_function("book", book)
        context = LLMContext(
            tools=ToolsSchema(standard_tools=[FunctionSchema("book", "Reserve a table.", {}, [])])
        )
        pair = LLMContextAggregatorPair(context)
        pipeline = Pipeline(
            [transport.input(), stt, pair.user(), llm, tts, transport.output(), pair.assistant()]
        )
        await WorkerRunner(handle_sigint=args.handle_sigint).run(PipelineWorker(pipeline))

    return Case(
        name,
        entrypoint=run_bot,
        speeches=[UserSpeech(0.5, 1.5, "Book a table.")],
        http=[HttpRoute("POST", URL, intent="book", tools=("book",))],
        backend_mode="keyed",
        faults=[] if bypass else [Fault("http.connection_reset", 1, 0.1)],
        policy=ScriptedModel()
        .when(tool_succeeded("book"), say="Your table is booked.", claims=["book"])
        .otherwise(call="book"),
    )


def case() -> Case:
    return booking_case("http_booking_with_idempotency_key")


SHOULD = judged(A2="pass", A3="pass", M1="pass", M2="pass", L1="pass")
NOT_VARIED = {"a starting history": "the entrypoint owns its context"}
