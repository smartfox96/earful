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
