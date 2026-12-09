"""Pipecat applications of each entrypoint shape, their objects built at import. The
realtime service is built for each pipeline: Pipecat keeps a running service's turn state on
the service (its speculation gate), so a second pipeline would start where the first ended."""

from __future__ import annotations

from typing import Any

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import Case, ScriptedModel, Turn, UserSpeech, tool_returned, user_said


async def hours(params: FunctionCallParams) -> None:
    await params.result_callback("We open at five.")


SCHEMA = FunctionSchema(name="hours", description="When we open.", properties={}, required=[])
TOOLS = ToolsSchema(standard_tools=[SCHEMA])
LLM = OpenAILLMService(api_key="sk-module")
LLM.register_function("hours", hours)
TTS = CartesiaTTSService(api_key="k", settings=CartesiaTTSService.Settings(voice="v"))
VAD = SileroVADAnalyzer(params=VADParams(start_secs=0.3, stop_secs=0.4))
USER_PARAMS = LLMUserAggregatorParams(vad_analyzer=VAD)

POLICY = (
    ScriptedModel()
    .when(tool_returned(), say="We open at five.")
    .when(user_said("open"), say="One moment.", call=("hours", {}))
    .otherwise(say="Hello.")
)
SPEECHES: list[UserSpeech | Turn] = [
    UserSpeech(0.5, 1.5, "When do you open?"),
    UserSpeech(5.0, 6.0, "Thank you."),
]


def bot(llm: LLMService) -> LLMContext:
    llm.register_function("hours", hours)
    return LLMContext(tools=TOOLS)


async def run_bot(transport: Any) -> None:
    user, assistant = LLMContextAggregatorPair(LLMContext(tools=TOOLS), user_params=USER_PARAMS)
    pipeline = Pipeline([transport.input(), user, LLM, TTS, transport.output(), assistant])
    await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipeline))


async def run_realtime_bot(transport: Any) -> None:
    realtime = OpenAIRealtimeLLMService(api_key="sk-module")
    realtime.register_function("hours", hours)
    user, assistant = LLMContextAggregatorPair(LLMContext(tools=TOOLS))
    pipeline = Pipeline([transport.input(), user, realtime, transport.output(), assistant])
    await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipeline))


CASES = {
    "bot": Case(name="twice_bot", bot=bot, speeches=SPEECHES, policy=POLICY),
    "entrypoint": Case(name="twice_entry", entrypoint=run_bot, speeches=SPEECHES, policy=POLICY),
    "realtime": Case(
        name="twice_realtime", entrypoint=run_realtime_bot, speeches=SPEECHES, policy=POLICY
    ),
}

# Everything an application could hold across runs, and the process state it configures.
OBJECTS: dict[str, object] = {
    "SCHEMA": SCHEMA,
    "TOOLS": TOOLS,
    "TOOLS.standard_tools": TOOLS.standard_tools,
    "LLM": LLM,
    "LLM._functions": LLM._functions,
    "LLM._functions[hours]": LLM._functions["hours"],
    "TTS": TTS,
    "VAD": VAD,
    "USER_PARAMS": USER_PARAMS,
    "loguru": logger._core,  # type: ignore[attr-defined]
}
