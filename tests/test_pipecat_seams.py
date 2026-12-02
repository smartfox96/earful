"""Direct contract tests for every private framework touchpoint in ``earful.pipecat.seams``."""

import pytest

pytest.importorskip("pipecat")

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.llm_service import LLMService
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.turns.user_start.transcription_user_turn_start_strategy import (
    TranscriptionUserTurnStartStrategy,
)
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.utils.base_object import BaseObject
from pipecat.workers.runner import WorkerRunner

from earful.pipecat import seams


class _DummyProcessor(FrameProcessor):
    pass


def test_llm_service_private_function_registry_and_extensions():
    src = LLMService()
    dst = LLMService()
    seams.check_service(src)
    assert isinstance(seams.registered(src), dict)
    cancel = seams.cancel_tools(src)
    assert isinstance(cancel, (set, frozenset, list, dict))
    assert isinstance(seams.extensions(src), list)

    async def my_tool(params):
        pass

    src.register_function("my_tool", my_tool)
    assert seams.declared_functions(src) == ["my_tool"]
    seams.copy_llm_functions(src, dst)
    assert "my_tool" in seams.registered(dst)

    schema = ToolsSchema(
        standard_tools=[FunctionSchema(name="my_tool", description="d", properties={}, required=[])]
    )
    seams.sync_handlers(dst, schema)


def test_aggregator_and_turn_controller_private_slots():
    ctx = LLMContext([{"role": "system", "content": "sys"}])
    pair = LLMContextAggregatorPair(ctx)
    user = pair.user()
    assistant = pair.assistant()

    u_params = seams.aggregator_params(user)
    a_params = seams.aggregator_params(assistant)
    assert u_params is not None and a_params is not None
    assert seams.summaries_enabled(a_params) is False
    assert seams.external_summary_model(a_params, None) is False

    tc = seams.turn_controller(user)
    assert tc is not None
    strategies = tc.user_turn_strategies
    assert strategies is not None
    assert strategies.start
    seams.interruptions_enabled(strategies.start[0])

    start_tr = TranscriptionUserTurnStartStrategy(use_interim=False)
    assert seams.uses_interim(start_tr) is False
    stop_to = SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.75)
    assert seams.speech_timeout(stop_to) == 0.75

    assert seams.virtualize_vad(user) == (None, None, None)

    class _DummyVAD(VADAnalyzer):
        def num_frames_required(self) -> int:
            return 1

        def voice_confidence(self, buffer: bytes) -> float:
            return 0.0

    vad = _DummyVAD(params=VADParams(start_secs=0.3, stop_secs=0.7))
    pair_vad = LLMContextAggregatorPair(
        ctx,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=vad,
            user_turn_strategies=UserTurnStrategies(start=[start_tr], stop=[stop_to]),
        ),
    )
    user_vad = pair_vad.user()
    found_vad, start_s, stop_s = seams.virtualize_vad(user_vad)
    assert found_vad is vad and start_s == 0.3 and stop_s == 0.7
    assert seams.aggregator_params(user_vad).vad_analyzer is None
    assert user_vad._vad_controller is None

    analyzer_strats = seams.turn_analyzer_strategies(user)
    assert isinstance(analyzer_strats, list)
    if analyzer_strats:
        replacement = object()
        prev = seams.replace_turn_analyzer(analyzer_strats[0], replacement)
        assert prev is not None
    seams.zero_realtime_handoff_delay(user)


@pytest.mark.asyncio
async def test_pipeline_and_worker_mutation_seams():
    p1, p2, p3, tap = _DummyProcessor(), _DummyProcessor(), _DummyProcessor(), _DummyProcessor()
    inner = Pipeline([p1])
    outer = Pipeline([inner, p2])
    worker = PipelineWorker(outer, enable_rtvi=False, enable_turn_tracking=False)

    wp = seams.worker_pipeline(worker)
    assert isinstance(wp, Pipeline)
    assert seams.worker_rtvis(worker) == []
    seams.configure_worker(worker, clock=None, sample_rate=24000)

    replacement = _DummyProcessor()
    assert seams.replace_in_pipeline(wp, p1, replacement) is True
    assert seams.insert_after_in_pipeline(wp, replacement, p3) is True
    seams.append_to_pipeline(wp, tap)
    assert wp._processors[-2] is tap

    runner = WorkerRunner(handle_sigint=False)
    assert seams.runner_workers(runner) == []


@pytest.mark.asyncio
async def test_base_object_events_and_openai_realtime_hooks():
    src = BaseObject()
    dst = BaseObject()
    seams.register_transport_event(src, "on_custom")
    seams.register_transport_event(dst, "on_custom")
    seen = []

    @src.event_handler("on_custom")
    async def handle(_obj):
        seen.append("called")

    assert seams.has_event_handlers(src, "on_custom") is True
    seams.copy_event_handlers(src, dst)
    assert seams.has_event_handlers(dst, "on_custom") is True

    intercepted = []

    def witness(obj, name, fn):
        intercepted.append(name)
        return fn

    with seams.invoke_handlers(witness):
        await seams.call_event(dst, "on_custom")
    assert "on_custom" in intercepted
    assert seen == ["called"]

    rt = OpenAIRealtimeLLMService(api_key="sk-test")
    assert seams.is_realtime_llm(rt) is True
    assert seams.is_openai_realtime_llm(rt) is True
    assert isinstance(seams.realtime_turn_detection_disabled(rt), bool)
    assert callable(getattr(rt, "_receive_task_handler", None))
    seams.attach_realtime_transport(rt, handle, handle)


def test_tool_expects_reply_and_cancelled_async_payload_seams():
    from pipecat.frames.frames import FunctionCallResultProperties
    from pipecat.processors.aggregators import async_tool_messages

    assert seams.tool_expects_reply(None, None) is False
    assert seams.tool_expects_reply(None, FunctionCallResultProperties(run_llm=True)) is False
    assert seams.tool_expects_reply({"ok": True}, None) is True
    assert (
        seams.tool_expects_reply({"ok": True}, FunctionCallResultProperties(run_llm=True)) is True
    )
    assert (
        seams.tool_expects_reply({"ok": True}, FunctionCallResultProperties(run_llm=False)) is False
    )

    cancelled = async_tool_messages.parse_message(
        async_tool_messages.build_cancelled_message("call_1")
    )
    final_ok = async_tool_messages.parse_message(
        async_tool_messages.build_final_result_message("call_1", '{"ok": true}')
    )
    assert seams.is_cancelled_async_payload(cancelled) is True
    assert seams.is_cancelled_async_payload(final_ok) is False
    assert seams.is_cancelled_async_payload(None) is False


def test_offered_tool_specs_tool_choice_and_token_usage_seams():
    plain_ctx = LLMContext()
    assert seams.offered_tool_specs(plain_ctx) is None
    assert seams.context_tool_choice(plain_ctx) is None

    fn_schema = FunctionSchema(
        name="lookup",
        description="Look up.",
        properties={"query": {"type": "string"}},
        required=["query"],
    )
    ctx_with_tools = LLMContext(
        tools=ToolsSchema(standard_tools=[fn_schema]),
        tool_choice="required",
    )
    specs = seams.offered_tool_specs(ctx_with_tools)
    assert specs is not None and "lookup" in specs
    assert specs["lookup"].properties == frozenset({"query"})
    assert specs["lookup"].required == frozenset({"query"})
    assert seams.context_tool_choice(ctx_with_tools) == "required"

    usage = seams.token_usage(10, 5)
    assert usage.prompt_tokens == 10
    assert usage.completion_tokens == 5
    assert usage.total_tokens == 15
