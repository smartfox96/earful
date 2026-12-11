"""Regression tests for pre-1.0.1 Pipecat adapter audit fixes (Workstream 5)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.frames.frames import LLMUpdateSettingsFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators import async_tool_messages
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.services.tts_service import TTSService
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import (
    ExternalUserTurnStrategies,
    StrategyMode,
    UserTurnStrategies,
    UserTurnStrategiesParams,
)
from pipecat.workers.runner import WorkerRunner

from earful.core.search import CaseRefused
from earful.pipecat import (
    Case,
    ScriptedModel,
    Turn,
    UserSpeech,
    run_case,
)
from earful.pipecat.container import FakeRunnerArguments, ScriptedTurnAnalyzer
from earful.pipecat.memory import summarize
from earful.pipecat.realtime_ws import _wire_tool_specs
from earful.pipecat.scaffold import scaffold
from earful.pipecat.tools import ToolWitness


class _FakeVAD(VADAnalyzer):
    def num_frames_required(self) -> int:
        return 1

    def voice_confidence(self, buffer: bytes) -> float:
        return 0.0


class _DummyTTS(TTSService):
    async def run_tts(self, text: str, context_id: str):
        yield None


def test_official_runner_args_bot_and_create_transport_with_vad_and_events():
    seen: dict[str, Any] = {"events": []}

    async def bot(args: RunnerArguments) -> None:
        transport = await create_transport(
            args,
            {
                "webrtc": lambda: SimpleNamespace(
                    vad_analyzer=_FakeVAD(params=VADParams(start_secs=0.35, stop_secs=0.75))
                )
            },
        )
        llm = LLMService()
        ctx = LLMContext([{"role": "system", "content": "Help."}])
        pair = LLMContextAggregatorPair(ctx)
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, _DummyTTS(), transport.output(), pair.assistant()]
        )
        worker = PipelineWorker(pipeline, enable_rtvi=False, enable_turn_tracking=False)

        @transport.event_handler("on_client_ready")
        async def _ready(_t) -> None:
            seen["events"].append("ready")

        @transport.event_handler("on_participant_joined")
        async def _joined(_t, participant) -> None:
            seen["events"].append(f"joined:{participant.pc_id}")

        @transport.event_handler("on_joined")
        async def _on_joined(_t) -> None:
            seen["events"].append("on_joined")

        runner = PipelineRunner(handle_sigint=True, handle_sigterm=True)
        await runner.add_workers(worker)
        await runner.run(auto_end=False)

    res = run_case(
        Case(
            name="official-runner-args",
            entrypoint=bot,
            speeches=[UserSpeech(0.5, 1.2, "Hello")],
            policy=ScriptedModel().otherwise(say="Welcome."),
        )
    )
    assert not res.invalid, res.invalid
    assert "ready" in seen["events"]
    assert "joined:virtual-client" in seen["events"]
    header = res.events[0]["data"]["scenario"]
    assert header["providers"]["vad"]["min_speech_us"] == 350_000
    assert header["providers"]["vad"]["min_silence_us"] == 750_000
    # Full RunResult diagnostics parity with LiveKit.
    assert "pipecat-ai" in res.versions
    assert res.clock is not None
    assert res.stamp_errors == 0
    assert isinstance(res.framework_warnings, list)


def test_fake_runner_args_refuses_transport_specific_attributes():
    args = FakeRunnerArguments()
    for attr in ("room_url", "token", "webrtc_connection", "websocket"):
        with pytest.raises(CaseRefused, match="create_transport"):
            getattr(args, attr)


def test_composite_pipeline_subclass_external_strategies_and_multi_worker_refusals():
    # Subclass of Pipeline wrapping an LLM (like LLMWithBackend) must be refused cleanly.
    class _CompositePipeline(Pipeline):
        pass

    async def composite_entry(transport: Any) -> None:
        inner = _CompositePipeline([LLMService()])
        ctx = LLMContext()
        pair = LLMContextAggregatorPair(ctx)
        worker = PipelineWorker(
            Pipeline(
                [
                    transport.input(),
                    pair.user(),
                    inner,
                    _DummyTTS(),
                    transport.output(),
                    pair.assistant(),
                ]
            ),
            enable_rtvi=False,
            enable_turn_tracking=False,
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    with pytest.raises(CaseRefused, match="_CompositePipeline"):
        run_case(
            Case(
                name="composite-refused",
                entrypoint=composite_entry,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )

    # ExternalUserTurnStrategies refused in entrypoint mode.
    async def external_entry(transport: Any) -> None:
        ctx = LLMContext()
        pair = LLMContextAggregatorPair(
            ctx,
            user_params=LLMUserAggregatorParams(user_turn_strategies=ExternalUserTurnStrategies()),
        )
        worker = PipelineWorker(
            Pipeline(
                [
                    transport.input(),
                    pair.user(),
                    LLMService(),
                    _DummyTTS(),
                    transport.output(),
                    pair.assistant(),
                ]
            ),
            enable_rtvi=False,
            enable_turn_tracking=False,
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    with pytest.raises(CaseRefused, match="ExternalUserTurn"):
        run_case(
            Case(
                name="external-strategies-refused",
                entrypoint=external_entry,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )

    # Multiple PipelineWorkers on one WorkerRunner refused.
    async def multi_worker_entry(transport: Any) -> None:
        ctx = LLMContext()
        pair = LLMContextAggregatorPair(ctx)
        w1 = PipelineWorker(
            Pipeline(
                [
                    transport.input(),
                    pair.user(),
                    LLMService(),
                    _DummyTTS(),
                    transport.output(),
                    pair.assistant(),
                ]
            ),
            enable_rtvi=False,
            enable_turn_tracking=False,
        )
        w2 = PipelineWorker(Pipeline([]), enable_rtvi=False, enable_turn_tracking=False)
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(w1, w2)
        await runner.run()

    with pytest.raises(CaseRefused, match="2 PipelineWorkers"):
        run_case(
            Case(
                name="multi-worker-refused",
                entrypoint=multi_worker_entry,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )


def test_strategy_mode_all_timing_stop_timeout_override_and_module_llm_restore():
    shared_llm = LLMService()

    async def h(params: FunctionCallParams) -> None:
        await params.result_callback({"ok": True})

    async def entry(transport: Any) -> None:
        shared_llm.register_function("ping", h)
        ctx = LLMContext(
            [{"role": "system", "content": "Help."}],
            tools=ToolsSchema([FunctionSchema("ping", "Ping", {}, [])]),
        )
        pair = LLMContextAggregatorPair(
            ctx,
            user_params=LLMUserAggregatorParams(
                user_turn_strategies=UserTurnStrategies(
                    stop=[
                        TurnAnalyzerUserTurnStopStrategy(turn_analyzer=ScriptedTurnAnalyzer()),
                        SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.4),
                    ]
                ),
                user_turn_strategies_params=UserTurnStrategiesParams(stop_mode=StrategyMode.ALL),
            ),
        )
        worker = PipelineWorker(
            Pipeline(
                [
                    transport.input(),
                    pair.user(),
                    shared_llm,
                    _DummyTTS(),
                    transport.output(),
                    pair.assistant(),
                ]
            ),
            enable_rtvi=False,
            enable_turn_tracking=False,
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    assert not shared_llm.has_function("ping")
    res = run_case(
        Case(
            name="strategy-mode-all",
            entrypoint=entry,
            user_turn_stop_timeout=3.0,
            speeches=[UserSpeech(0.5, 1.2, "Hi")],
            policy=ScriptedModel().otherwise(say="Hello."),
        )
    )
    assert not res.invalid, res.invalid
    # Module-level shared_llm._functions restored after run.
    assert not shared_llm.has_function("ping")
    sess = res.events[0]["data"]["scenario"]["session"]
    assert sess["min_endpointing_delay_us"] == 400_000
    assert sess["turn_end_delay_us"] == 200_000 + 400_000
    assert sess["max_endpointing_delay_us"] == 3_000_000


def test_realtime_wire_retrieve_delete_create_and_nested_tool_specs():
    nested = [
        {
            "type": "function",
            "function": {
                "name": "book",
                "parameters": {
                    "type": "object",
                    "properties": {"table": {"type": "integer"}},
                    "required": ["table"],
                },
            },
        }
    ]
    specs = _wire_tool_specs(nested)
    assert specs is not None and "book" in specs
    assert specs["book"].properties == frozenset({"table"})
    assert specs["book"].required == frozenset({"table"})

    # Test realtime text-modality + downstream TTS substitution and audio-modality refusal.
    async def audio_plus_tts(transport: Any) -> None:
        rt = OpenAIRealtimeLLMService(api_key="sk-test")
        ctx = LLMContext()
        pair = LLMContextAggregatorPair(ctx)
        worker = PipelineWorker(
            Pipeline(
                [
                    transport.input(),
                    pair.user(),
                    rt,
                    _DummyTTS(),
                    transport.output(),
                    pair.assistant(),
                ]
            ),
            enable_rtvi=False,
            enable_turn_tracking=False,
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    with pytest.raises(CaseRefused, match="audio-modality"):
        run_case(
            Case(
                name="rt-audio-tts-refused",
                entrypoint=audio_plus_tts,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )


def test_intermediate_async_tool_skipped_case_check_and_scaffold_direct_schema(tmp_path: Path):
    # Intermediate async_tool status envelopes are skipped in summarize().
    inter = async_tool_messages.build_intermediate_result_message("call-1", '{"step": 1}')
    assert summarize([inter], {}, None) == []

    # Case.check() and mode-exclusive validation.
    def my_bot(llm: LLMService) -> LLMContext:
        return LLMContext()

    Case(name="ok", bot=my_bot, speeches=[], policy=ScriptedModel()).check()
    with pytest.raises(ValueError, match="runner_args_body"):
        Case(
            name="bad",
            bot=my_bot,
            runner_args_body={"k": "v"},
            speeches=[],
            policy=ScriptedModel(),
        ).check()

    # Direct function schema extracted during scaffold (earful init).
    bot_file = tmp_path / "direct_bot.py"
    bot_file.write_text(
        "from pipecat.processors.aggregators.llm_context import LLMContext\n"
        "async def reserve(params, seats: int):\n"
        "    '''Reserve a table.'''\n"
        "    await params.result_callback({'seats': seats})\n"
        "def make_bot(llm):\n"
        "    llm.register_direct_function(reserve)\n"
        "    return LLMContext()\n"
    )
    made = scaffold(f"{bot_file}:make_bot", writes=("reserve",), directory=tmp_path)
    assert '"seats"' in made.source
    assert "without a schema" not in made.source


def test_llm_update_settings_frame_not_double_pushed():
    from earful.core.ledger import Ledger
    from earful.pipecat.providers import ScriptedLLM

    other = LLMService()
    ledger = Ledger(lambda: 0)
    model = ScriptedLLM(
        ledger,
        ScriptedModel(),
        [],
        ToolWitness(ledger, {}),
        ttft_us={},
        duration_us={},
    )
    pushed: list[Any] = []

    async def _capture(frame: Any, direction: Any = None) -> None:
        pushed.append(frame)

    model.push_frame = _capture
    frame = LLMUpdateSettingsFrame(delta=None, service=other)

    async def _run() -> None:
        await model.process_frame(frame, None)

    asyncio.run(_run())
    assert pushed.count(frame) == 1
