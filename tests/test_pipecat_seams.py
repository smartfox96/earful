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
from earful.scripted import patches


@pytest.fixture(autouse=True)
def _in_a_run():
    """A seam changes a framework object only inside a run, which undoes it: each test is one."""
    with patches.scope():
        yield


class _DummyProcessor(FrameProcessor):
    pass


def test_llm_service_registration_tap_and_extensions():
    src, dst = LLMService(), LLMService()

    async def named(params):
        pass

    async def direct(params):
        pass

    src.register_function("prebuilt", named)
    with seams.tap_llm_registrations() as tap:
        fresh = LLMService()
        fresh.register_function("named", named, timeout_secs=7)
        fresh.register_direct_function(direct)
        assert set(tap.records[fresh]) == {"named", "direct"}
        tap.copy(fresh, dst)
        assert dst.has_function("named") and dst.has_function("direct")
        fresh.unregister_direct_function(direct)
        fresh.unregister_function("named")
        tap.copy(fresh, src)
        assert not src.has_function("named") and not src.has_function("direct")
        tap.copy(src, dst)
        assert dst.has_function("prebuilt")
    assert seams.builtin_tool_names(src) == set()
    assert isinstance(seams.extensions(src), list)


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
    (schema,) = seams.openai_tool_schemas(ctx_with_tools)
    assert schema == {"type": "function", "function": fn_schema.to_default_dict()}
    wire = {"type": "function", **fn_schema.to_default_dict()}
    assert seams.openai_wire_tool_schemas([wire]) == [schema]

    usage = seams.token_usage(10, 5)
    assert usage.prompt_tokens == 10
    assert usage.completion_tokens == 5
    assert usage.total_tokens == 15


def test_every_exported_seam_function_is_exercised_here():
    from seam_contracts import assert_seams_exercised

    assert_seams_exercised(seams, __file__)


def test_service_schema_and_frame_members():
    from pipecat.frames.frames import TextFrame, TTSTextFrame

    async def reserve(params):
        pass

    tool = FunctionSchema("reserve", "Reserve a table", {}, [], handler=reserve)
    schema = ToolsSchema(standard_tools=[tool])
    context = LLMContext(tools=schema)
    assert seams.advertised_tools(context) is schema
    assert seams.schema_handlers(schema) == [tool]
    assert seams.schema_handlers(ToolsSchema(standard_tools=[])) == []

    speech = TTSTextFrame(text="Ready.", text_type="sentence", context_id="reply-4")
    assert seams.context_id(speech) == "reply-4"
    assert seams.context_id(TextFrame("Ready.")) is None
    assert seams.client_id({"id": "guest"}, "fallback") == "guest"
    assert seams.client_id({}, "fallback") == "fallback"

    service = OpenAIRealtimeLLMService(api_key="sk-test", model="gpt-realtime")
    assert seams.service_model(service) == "gpt-realtime"
    assert seams.service_member(service, "settings") is service.settings
    with pytest.raises(ValueError, match="missing_member"):
        seams.service_member(service, "missing_member")


def test_service_forwarding_and_tool_registration():
    from pipecat.services.tts_service import TTSService

    source, target = LLMService(), LLMService()
    seams.forward_llm_methods(source, target)

    async def reserve(params):
        pass

    source.register_function("reserve", reserve)
    assert source.has_function("reserve")
    assert source.push_frame == target.push_frame
    assert source.queue_frame == target.queue_frame
    assert source.add_event_handler == target.add_event_handler
    source.register_direct_function(reserve)
    source.unregister_function("reserve")
    assert not source.has_function("reserve")

    class Voice(TTSService):
        async def run_tts(self, text, context_id):
            yield None

    app_voice, scripted_voice = Voice(), Voice()
    seams.forward_tts_methods(app_voice, scripted_voice)

    async def transform(text, text_type):
        return text.upper()

    app_voice.add_text_transformer(transform, "sentence")
    assert seams.tts_text_transforms(scripted_voice) == [("sentence", transform)]
    assert seams.tts_text_transforms(app_voice) == []
    assert app_voice.push_frame == scripted_voice.push_frame
    assert app_voice.queue_frame == scripted_voice.queue_frame
    assert app_voice.add_event_handler == scripted_voice.add_event_handler


@pytest.mark.asyncio
async def test_runner_patch_and_processing_wrappers():
    from pipecat.frames.frames import TextFrame
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.processors.frame_processor import FrameDirection

    seen = []

    async def on_run(runner, original, worker, *, auto_end):
        seen.append((runner, original, worker, auto_end))

    runner = WorkerRunner(handle_sigint=False)
    pipeline_runner = PipelineRunner(handle_sigint=False)
    original = type(runner).run
    pipeline_original = type(pipeline_runner).run
    with seams.patch_runner_run(on_run):
        await runner.run("worker", auto_end=False)
        await pipeline_runner.run("pipeline")
    assert seen == [
        (runner, original, "worker", False),
        (pipeline_runner, pipeline_original, "pipeline", True),
    ]
    assert type(runner).run is original and type(pipeline_runner).run is pipeline_original

    processor = _DummyProcessor()
    current = processor.process_frame
    push = processor.push_frame
    frame = TextFrame("Menu")
    direction = FrameDirection.DOWNSTREAM
    called = []

    def wrap(method):
        async def record(*args):
            called.append((method, args))

        return record

    seams.wrap_process_frame(processor, wrap)
    await processor.process_frame(frame, direction)
    wrapped = processor.process_frame
    seams.wrap_processor_frames(processor, wrap, wrap)
    await processor.process_frame(frame, direction)
    await processor.push_frame(frame, direction)
    assert called == [
        (current, (frame, direction)),
        (wrapped, (frame, direction)),
        (push, (frame, direction)),
    ]


@pytest.mark.asyncio
async def test_realtime_websocket_install_and_teardown(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    rt = OpenAIRealtimeLLMService(api_key="sk-test")
    ws = AsyncMock()
    receive = object()
    start = Mock(return_value=receive)
    cancel = AsyncMock()
    handler = Mock(return_value="receive coroutine")
    monkeypatch.setattr(rt, "create_task", start)
    monkeypatch.setattr(rt, "_receive_task_handler", handler)
    monkeypatch.setattr(rt, "cancel_task", cancel)

    seams.install_realtime_websocket(rt, ws)
    assert rt._websocket is ws
    assert rt._receive_task is receive
    start.assert_called_once_with("receive coroutine")

    rt._api_session_ready = True
    await seams.teardown_realtime_websocket(rt)
    ws.close.assert_awaited_once()
    cancel.assert_awaited_once_with(receive, timeout=1.0)
    assert rt._websocket is rt._receive_task is None
    assert not rt._disconnecting and not rt._api_session_ready


def test_turn_completion_replacement_keeps_declared_stops_and_supplies_fallback():
    from pipecat.turns.user_stop import LLMTurnCompletionUserTurnStopStrategy

    for keep_timeout in (True, False):
        timeout = SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.25)
        completion = LLMTurnCompletionUserTurnStopStrategy()
        params = LLMUserAggregatorParams(
            user_turn_strategies=UserTurnStrategies(
                stop=[timeout, completion] if keep_timeout else [completion]
            )
        )
        user = LLMContextAggregatorPair(LLMContext(), user_params=params).user()
        assert seams.virtualize_turn_completion(user, 0.8) == type(completion).__name__
        controller = seams.turn_controller(user)
        (stop,) = controller.user_turn_strategies.stop
        assert seams.speech_timeout(stop) == (0.25 if keep_timeout else 0.8)
        assert controller._user_turn_stop_strategies == [stop]
        assert seams.virtualize_turn_completion(user, 0.8) is None


def test_settings_carried_to_the_scripted_parties_and_state_put_back():
    from loguru import logger
    from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
    from pipecat.processors.audio.vad_processor import VADProcessor
    from pipecat.services.tts_service import TTSService

    app, model = LLMService(function_call_timeout_secs=1.0, run_in_parallel=False), LLMService()
    carried = seams.carry_llm_settings(app, model)
    assert carried == {"llm.function_call_timeout_secs": 1.0, "llm.run_in_parallel": False}
    assert seams.carry_llm_settings(app, model) == {}

    class Voice(TTSService):
        async def run_tts(self, text, context_id):
            yield None

    plain = Voice()
    assert seams.gives_word_times(Voice(push_text_frames=False))
    assert not seams.gives_word_times(plain)
    with patches.scope():
        seams.give_word_times(plain)
        assert seams.gives_word_times(plain)
    assert not seams.gives_word_times(plain)

    class Quiet(VADAnalyzer):
        def num_frames_required(self) -> int:
            return 1

        def voice_confidence(self, buffer: bytes) -> float:
            return 0.0

    vad = Quiet(params=VADParams(start_secs=0.4, stop_secs=0.9))
    assert seams.processor_vad(VADProcessor(vad_analyzer=vad)) == (vad, 0.4, 0.9)

    before = dict(vars(app))
    with patches.scope():
        seams.keep_state(app)
        app._run_in_parallel = True
    assert vars(app) == before

    switches = logger._core.activation_list
    with patches.scope():
        seams.keep_log_activation(logger)
        logger.disable("pipecat.earful_probe")
    assert logger._core.activation_list is switches


@pytest.mark.asyncio
async def test_observe_tasks_and_observers_seams():
    import asyncio

    from pipecat.observers.base_observer import BaseObserver
    from pipecat.pipeline.worker_observer import WorkerObserver, _PipelineStartedSignal
    from pipecat.utils.asyncio.task_manager import TaskManager, TaskManagerParams

    seen: list[tuple[str, str]] = []

    def record(exc: BaseException, where: str) -> None:
        seen.append((type(exc).__name__, where))

    class BrokenObserver(BaseObserver):
        async def on_pipeline_started(self) -> None:
            raise RuntimeError("obs fail")

    tm = TaskManager()
    tm.setup(TaskManagerParams(loop=asyncio.get_running_loop()))
    wo = WorkerObserver()
    with patches.scope(), seams.observe_tasks(record), seams.observe_observers(record):

        async def boom() -> None:
            raise ValueError("task fail")

        task = tm.create_task(boom(), name="probe")
        await task
        with pytest.raises(RuntimeError, match="obs fail"):
            await wo._notify_observer(BrokenObserver(), _PipelineStartedSignal())

    assert ("ValueError", "task probe") in seen
    assert ("RuntimeError", "observer BrokenObserver") in seen


@pytest.mark.asyncio
async def test_ensure_fresh_loop_rejects_service_bound_to_prior_loop():
    import asyncio
    from types import SimpleNamespace

    from earful.core.search import CaseRefused

    fresh = SimpleNamespace(q=asyncio.Queue())
    seams.ensure_fresh_loop(fresh)

    stale = SimpleNamespace(q=SimpleNamespace(_loop=object()))
    with pytest.raises(CaseRefused, match="reused across runs"):
        seams.ensure_fresh_loop(stale)


@pytest.mark.asyncio
async def test_pre_101_pipecat_seams():
    from types import SimpleNamespace

    from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
    from pipecat.runner import utils as runner_utils

    assert seams.client_id({"pc_id": "pc-9"}, "fallback") == "pc-9"
    assert seams.client_id(SimpleNamespace(pc_id="pc-8"), "fallback") == "pc-8"

    runner = WorkerRunner(handle_sigint=True, handle_sigterm=True)
    seams.disable_runner_signals(runner)
    assert runner._handle_sigint is False
    assert runner._handle_sigterm is False

    async def _fake_ct(_args, _params):
        return "virtual-transport"

    def _entry():
        return runner_utils.create_transport

    with seams.patch_create_transport(_entry, _fake_ct):
        assert runner_utils.create_transport is _fake_ct

    class _DummyVAD(VADAnalyzer):
        def num_frames_required(self) -> int:
            return 1

        def voice_confidence(self, buffer: bytes) -> float:
            return 0.0

    vad = _DummyVAD(params=VADParams(start_secs=0.25, stop_secs=0.65))
    found = seams.extract_transport_vad(
        {"webrtc": lambda: SimpleNamespace(vad_analyzer=vad, turn_analyzer=None)}
    )
    assert found[:3] == (vad, 0.25, 0.65)

    obj = BaseObject()
    seams.register_transport_event(obj, "on_client_ready", sync=True)
    called: list[str] = []

    @obj.event_handler("on_client_ready")
    async def _ready_no_arg(_o):
        called.append("one")

    @obj.event_handler("on_client_ready")
    async def _ready_with_arg(_o, client):
        called.append(f"two:{client}")

    await seams.call_event_adaptive(obj, "on_client_ready", "c1")
    assert called == ["one", "two:c1"]

    user = LLMContextAggregatorPair(LLMContext()).user()
    assert seams.stop_mode(user) in ("all", "first")
    seams.set_stop_timeout(user, 2.5)
    assert seams.aggregator_params(user).user_turn_stop_timeout == 2.5

    from pipecat.services.openai.realtime.events import SessionProperties

    rt_audio = OpenAIRealtimeLLMService(api_key="sk-test")
    assert seams.realtime_outputs_text_only(rt_audio) is False
    rt_text = OpenAIRealtimeLLMService(
        api_key="sk-test",
        settings=OpenAIRealtimeLLMService.Settings(
            session_properties=SessionProperties(output_modalities=["text"])
        ),
    )
    assert seams.realtime_outputs_text_only(rt_text) is True

    svc = LLMService()
    missing: list[str] = []
    seams.wrap_missing_function_handler(svc, missing.append)

    async def _cb(_res, *, properties=None):
        _ = properties

    await svc._missing_function_call_handler(
        SimpleNamespace(function_name="nope", tool_call_id="call-42", result_callback=_cb)
    )
    assert missing == ["call-42"]
