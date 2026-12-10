"""Each row of the Pipecat adapter's table of application settings, shown on an entrypoint:
the setting is carried over, overridden and named in the header, or the case is refused."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.frames.frames import TTSAudioRawFrame, TTSSpeakFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.service_switcher import ServiceSwitcher
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.settings import TTSSettings
from pipecat.services.tts_service import TTSService
from pipecat.workers.runner import WorkerRunner

from earful.core.search import CaseRefused
from earful.pipecat import Case, ScriptedModel, UserSpeech, run_case, tool_returned
from earful.pipecat.settings import SETTINGS
from earful.scripted.settings import CARRIED, OVERRIDDEN, REFUSED


class Voice(TTSService):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(sample_rate=24000, settings=TTSSettings(model="v", voice=None), **kwargs)

    async def run_tts(self, text: str, context_id: str) -> Any:
        yield TTSAudioRawFrame(b"\x01\x00" * 480, 24000, 1, context_id=context_id)


class Quiet(VADAnalyzer):
    def num_frames_required(self) -> int:
        return 1

    def voice_confidence(self, buffer: bytes) -> float:
        return 0.0


def _entrypoint(*middle: Any, llm: Any = None, worker: dict[str, Any] | None = None) -> Any:
    async def run_bot(transport: Any) -> None:
        model = llm or OpenAILLMService(api_key="sk-x")
        pair = LLMContextAggregatorPair(LLMContext(tools=TOOLS))
        procs = [transport.input(), *middle, pair.user(), model, transport.output()]
        pipeline = Pipeline([*procs, pair.assistant()])
        await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipeline, **(worker or {})))

    return run_bot


TOOLS = ToolsSchema(standard_tools=[FunctionSchema("slow", "d", {}, [])])
SAY = ScriptedModel().otherwise(say="Good morning.")


def _run(entrypoint: Any, policy: Any = SAY, **options: Any) -> Any:
    case = Case(
        name="setting",
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Hello there.")],
        policy=policy,
        **options,
    )
    return run_case(case, 0, require_valid=False)


def _header(result: Any) -> dict[str, Any]:
    return result.events[0]["data"]["scenario"]


def test_a_service_inside_a_switcher_refuses_the_case_naming_the_switcher():
    with pytest.raises(CaseRefused, match="Voice.* sits inside a ServiceSwitcher"):
        _run(_entrypoint(ServiceSwitcher(services=[Voice()])))


def test_a_second_voice_in_the_pipeline_refuses_the_case():
    with pytest.raises(CaseRefused, match="a second TTSService"):
        _run(_entrypoint(Voice(), Voice()))


def test_the_model_services_function_call_timeout_is_carried_over():
    async def slow(params: FunctionCallParams) -> None:
        await asyncio.sleep(5.0)
        await params.result_callback("done")

    llm = OpenAILLMService(api_key="sk-x", function_call_timeout_secs=1.0)
    llm.register_function("slow", slow)
    policy = ScriptedModel().when(tool_returned(), say="Done.").otherwise(call=("slow", {}))
    result = _run(_entrypoint(llm=llm), policy)
    tools = [(e["t_us"], e["kind"]) for e in result.events if e["kind"].startswith("tool.")]
    assert [kind for _, kind in tools] == ["tool.called", "tool.cancelled"]
    assert tools[1][0] - tools[0][0] == 1_000_000
    assert _header(result)["carried"]["llm.function_call_timeout_secs"] == 1.0


def test_a_vad_processors_timing_is_carried_over():
    vad = VADProcessor(vad_analyzer=Quiet(params=VADParams(start_secs=0.5, stop_secs=0.8)))
    header = _header(_run(_entrypoint(vad)))
    assert header["providers"]["vad"] == {"min_speech_us": 500_000, "min_silence_us": 800_000}
    assert header["substituted"]["vad"] == "Quiet"


def test_the_workers_idle_timeout_is_carried_over():
    fired = []

    async def run_bot(transport: Any) -> None:
        pair = LLMContextAggregatorPair(LLMContext())
        procs = [transport.input(), pair.user(), OpenAILLMService(api_key="sk-x"), Voice()]
        pipeline = Pipeline([*procs, transport.output(), pair.assistant()])
        worker = PipelineWorker(pipeline, idle_timeout_secs=3.0, cancel_on_idle_timeout=False)

        @worker.event_handler("on_idle_timeout")
        async def idle(w: Any) -> None:
            fired.append(True)
            await w.queue_frame(TTSSpeakFrame("Are you still there?"))

        await WorkerRunner(handle_sigint=False).run(worker)

    _run(run_bot, hangup=8.0)
    assert fired


def test_a_voice_that_gives_word_times_is_followed():
    header = _header(_run(_entrypoint(Voice(push_text_frames=False))))
    assert header["carried"]["tts.word_timestamps"] is True
    assert header["providers"]["tts"]["word_timestamps"] is True


def test_asking_for_word_times_over_a_voice_without_them_is_named():
    header = _header(_run(_entrypoint(Voice()), tts_word_timestamps=True))
    assert header["substituted"]["tts.word_timestamps"] == "Voice(v) gives none"
    assert header["providers"]["tts"]["word_timestamps"] is True


def test_disabling_word_times_over_a_voice_with_them_is_named():
    header = _header(_run(_entrypoint(Voice(push_text_frames=False)), tts_word_timestamps=False))
    assert header["substituted"]["tts.word_timestamps"] == "Voice(v) gives word times"
    assert header["providers"]["tts"]["word_timestamps"] is False


SHOWN = {
    "a service inside a ServiceSwitcher, LLMSwitcher or ParallelPipeline": (
        test_a_service_inside_a_switcher_refuses_the_case_naming_the_switcher
    ),
    "a second LLMService or TTSService in the pipeline": (
        test_a_second_voice_in_the_pipeline_refuses_the_case
    ),
    "LLMService function_call_timeout_secs, run_in_parallel, group_parallel_tools, "
    "enable_async_tool_cancellation": test_the_model_services_function_call_timeout_is_carried_over,
    "that analyzer's start_secs and stop_secs": test_a_vad_processors_timing_is_carried_over,
    "PipelineWorker idle_timeout_secs": test_the_workers_idle_timeout_is_carried_over,
    "a voice that gives word times (push_text_frames=False)": (
        test_a_voice_that_gives_word_times_is_followed
    ),
    "Case(tts_word_timestamps=False) over a voice that gives them": (
        test_disabling_word_times_over_a_voice_with_them_is_named
    ),
    "Case(tts_word_timestamps=True) over a voice that gives none": (
        test_asking_for_word_times_over_a_voice_without_them_is_named
    ),
}
# Rows shown by tests that were there before the table.
ELSEWHERE = {
    "an STT, LLM or TTS service a Pipeline lists": "test_pipecat_entrypoint.py",
    "OpenAIRealtimeLLMService, its connection": "test_pipecat_realtime.py",
    "another speech-to-speech service": "test_pipecat_pipeline.py",
    "the VAD analyzer of the user aggregator or of a VADProcessor": "test_pipecat_entrypoint.py",
    "a turn analyzer such as SmartTurn": "test_pipecat_entrypoint.py",
    "LLM turn completion": "test_pipecat_entrypoint.py",
    "enable_auto_context_summarization": "test_pipecat_pipeline.py",
}


def test_every_row_of_the_table_is_shown_and_has_an_outcome():
    assert {row.name for row in SETTINGS} == SHOWN.keys() | ELSEWHERE.keys()
    assert {row.outcome for row in SETTINGS} == {CARRIED, OVERRIDDEN, REFUSED}
