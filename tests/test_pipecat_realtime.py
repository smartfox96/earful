"""Pipecat OpenAIRealtimeLLMService speech-to-speech integration tests."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.workers.runner import WorkerRunner

from earful import ContextPolicy, expect
from earful.pipecat import (
    Case,
    Fault,
    Intent,
    ScriptedModel,
    UserSpeech,
    effect,
    run_case,
    tool_succeeded,
    user_said,
)
from earful.pipecat.cases import MENU


async def _realtime_booking_bot(transport: Any, _args: Any) -> None:
    llm = OpenAIRealtimeLLMService(api_key="sk-test")

    async def create_booking(params: FunctionCallParams) -> None:
        receipt = await effect("book-table", dict(params.arguments))
        await params.result_callback(f"Confirmed booking {receipt}.")

    llm.register_function("create_booking", create_booking)
    context = LLMContext()
    pair = LLMContextAggregatorPair(context)
    pipeline = Pipeline([transport.input(), pair.user(), llm, transport.output(), pair.assistant()])
    worker = PipelineWorker(pipeline)
    runner = WorkerRunner(handle_sigint=False)
    await runner.run(worker)


async def _realtime_menu_bot(transport: Any, _args: Any) -> None:
    llm = OpenAIRealtimeLLMService(api_key="sk-test")
    context = LLMContext()
    pair = LLMContextAggregatorPair(context)
    pipeline = Pipeline([transport.input(), pair.user(), llm, transport.output(), pair.assistant()])
    worker = PipelineWorker(pipeline)
    runner = WorkerRunner(handle_sigint=False)
    await runner.run(worker)


def test_pipecat_realtime_booking_tool_call_and_determinism():
    case = Case(
        name="pc_realtime_booking",
        entrypoint=_realtime_booking_bot,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Book a table for two tonight.")],
        policy=ScriptedModel()
        .when(tool_succeeded(), say="Your table for two is booked.", claims=["book-table"])
        .otherwise(say="One moment.", call=("create_booking", {"guests": 2})),
        intents=[Intent("book-table", tools=("create_booking",))],
        context_policy=ContextPolicy(allow_synthetic_turns=True),
    )
    res1 = run_case(case, seed=3)
    res2 = run_case(case, seed=3)

    assert res1.hash == res2.hash
    header = res1.events[0]["data"]["scenario"]
    assert "realtime_llm" in header["substituted"]
    assert "OpenAIRealtimeLLMService" in header["substituted"]["realtime_llm"]
    assert res1.report.results["A1"].outcome == "not_exercised"
    assert res1.report.results["A2"].outcome == "pass"
    assert res1.report.results["A3"].outcome == "pass"
    assert res1.report.results["L1"].outcome == "pass"
    assert res1.report.results["M1"].outcome == "pass"
    assert res1.report.results["M2"].outcome == "pass"

    rule = expect(
        "effect_before_claim",
        expect.before(
            expect.effect_committed(intent="book-table"),
            expect.word_played(claim="book-table"),
        ),
    )
    assert rule.evaluate(res1.events).outcome == "pass"


def test_pipecat_realtime_barge_in_truncation_and_reconnect_fault():
    case = Case(
        name="pc_realtime_barge_in",
        entrypoint=_realtime_menu_bot,
        speeches=[
            UserSpeech(start=0.5, end=1.5, transcript="Tell me the menu."),
            UserSpeech(start=3.5, end=4.3, transcript="Stop."),
        ],
        policy=ScriptedModel().when(user_said("stop"), say="Okay, stopping.").otherwise(say=MENU),
        faults=[Fault("tts.reconnect_delay", 1, 0.25)],
    )
    res = run_case(case)
    truncs = [e for e in res.events if e["kind"] == "realtime.truncated"]
    assert truncs, "expected OpenAIRealtimeLLMService to send conversation.item.truncate"
    assert res.report.results["L1"].outcome == "pass"
    assert res.report.results["L2"].outcome == "pass"
    assert res.report.results["M1"].outcome == "pass"
