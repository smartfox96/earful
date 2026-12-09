"""Regression tests for Piece 6 Batch 2 Pipecat adapter single slips (PC2, PC11)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import Frame, LLMMessagesAppendFrame, TextFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.stt_service import STTService
from pipecat.workers.runner import WorkerRunner

from earful.core.checker import PASS
from earful.pipecat import (
    Case,
    ContextPolicy,
    Fault,
    ScriptedModel,
    UserSpeech,
    run_case,
    user_said,
)


class _DummySTT(STTService):
    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        if False:
            yield Frame()


def test_pc2_appended_assistant_message_does_not_misalign_memory_commits():
    class _InjectOnce(FrameProcessor):
        def __init__(self) -> None:
            super().__init__()
            self._done = False

        async def process_frame(self, frame: Any, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            await self.push_frame(frame, direction)
            if not self._done and isinstance(frame, TextFrame):
                self._done = True
                await self.push_frame(
                    LLMMessagesAppendFrame(
                        messages=[{"role": "assistant", "content": "Injected note."}]
                    ),
                    FrameDirection.DOWNSTREAM,
                )

    async def _entry(transport: Any, _args: Any) -> None:
        stt = _DummySTT()
        llm = OpenAILLMService(api_key="test")
        tts = CartesiaTTSService(
            api_key="test",
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [
                transport.input(),
                stt,
                pair.user(),
                llm,
                _InjectOnce(),
                tts,
                transport.output(),
                pair.assistant(),
            ]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))

    res = run_case(
        Case(
            name="pc2_context_append",
            entrypoint=_entry,
            speeches=[
                UserSpeech(0.5, 1.0, "First question."),
                UserSpeech(4.0, 4.5, "Second question."),
            ],
            policy=ScriptedModel()
            .when(user_said("Second"), say="Second answer.")
            .otherwise(say="First answer."),
            context_policy=ContextPolicy(allow_synthetic_turns=True),
        )
    )
    assert res.report.valid, res.report.invalid
    assert res.report.outcome("M1") == PASS
    assert res.report.outcome("M2") == PASS
    committed = [e["data"]["item"] for e in res.events if e["kind"] == "memory.committed"]
    assert [(m["text"], m["parts"][0]["call"]) for m in committed] == [
        ("First answer.", 1),
        ("Second answer.", 2),
    ]


def test_pc11_tts_stall_over_3s_does_not_corrupt_stamps():
    async def _entry(transport: Any, _args: Any) -> None:
        stt = _DummySTT()
        llm = OpenAILLMService(api_key="test")
        tts = CartesiaTTSService(
            api_key="test",
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), stt, pair.user(), llm, tts, transport.output(), pair.assistant()]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))

    res = run_case(
        Case(
            name="pc11_long_tts_stall",
            entrypoint=_entry,
            speeches=[UserSpeech(0.5, 1.0, "Tell me a story.")],
            policy=ScriptedModel().otherwise(
                say="Once upon a time in a quiet valley there lived a clever fox."
            ),
            faults=[Fault("tts.stall", 1, 3.5)],
        )
    )
    assert res.report.valid, res.report.invalid
    assert res.report.outcome("L1") == PASS
    assert res.report.outcome("M1") == PASS


def test_piece7_pipecat_realtime_reuse_refusal_sys_exit_and_enum_tool():
    import enum

    from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
    from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
    from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService

    from earful.core.search import CaseRefused

    module_rt = OpenAIRealtimeLLMService(api_key="test")

    async def _reused_entry(transport: Any, _args: Any) -> None:
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), pair.user(), module_rt, transport.output(), pair.assistant()]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))

    first = run_case(
        Case(
            name="pc_rt_reuse_1",
            entrypoint=_reused_entry,
            speeches=[UserSpeech(0.5, 1.0, "Hi.")],
            policy=ScriptedModel().otherwise(say="Hello."),
        )
    )
    assert first.report.valid, first.report.invalid

    with pytest.raises(CaseRefused, match="reused across runs on a different event loop"):
        run_case(
            Case(
                name="pc_rt_reuse_2",
                entrypoint=_reused_entry,
                speeches=[UserSpeech(0.5, 1.0, "Hi again.")],
                policy=ScriptedModel().otherwise(say="Hello again."),
            )
        )

    async def _exit_entry(_transport: Any, _args: Any) -> None:
        raise SystemExit(1)

    with pytest.raises(CaseRefused, match=r"sys\.exit\(1\)"):
        run_case(
            Case(
                name="pc_sys_exit",
                entrypoint=_exit_entry,
                speeches=[UserSpeech(0.5, 1.0, "Hi.")],
                policy=ScriptedModel().otherwise(say="Hello."),
            )
        )

    class _Status(enum.Enum):
        OK = "ok"

    async def _enum_entry(transport: Any, _args: Any) -> None:
        stt = _DummySTT()
        llm = OpenAILLMService(api_key="test")

        async def status_tool(params: Any) -> None:
            await params.result_callback(_Status.OK)

        llm.register_function("check_status", status_tool)
        tools = ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name="check_status", description="Status", properties={}, required=[]
                )
            ]
        )
        tts = CartesiaTTSService(
            api_key="test",
            settings=CartesiaTTSService.Settings(voice="test-voice"),
        )
        pair = LLMContextAggregatorPair(LLMContext(tools=tools))
        pipeline = Pipeline(
            [transport.input(), stt, pair.user(), llm, tts, transport.output(), pair.assistant()]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))

    enum_res = run_case(
        Case(
            name="pc_enum_tool",
            entrypoint=_enum_entry,
            speeches=[UserSpeech(0.5, 1.0, "Check.")],
            policy=ScriptedModel().otherwise(call=("check_status", {})),
        ),
        require_valid=False,
    )
    assert any(e["kind"] == "tool.returned" and e["data"]["text"] is None for e in enum_res.events)
