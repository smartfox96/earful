"""Pipecat tests for ContextPolicy, memory.committed, black-box L1, and earful.expect."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import FunctionCallParams, LLMService
from shapes.pipecat import greets_with_a_user_message, speaks_from_tool

import earful
from earful.core.checker import PASS, UNOBSERVABLE
from earful.pipecat import Case, ContextPolicy, Reply, ToolCall, UserSpeech, expect, run_case


def test_pipecat_greets_with_user_message_passes_when_synthetic_turns_declared():
    strict = run_case(
        dataclasses.replace(greets_with_a_user_message.case(), context_policy=ContextPolicy())
    )
    assert strict.report.outcome("M2") == UNOBSERVABLE
    assert strict.report.lost() == ["M2/undeclared-context-transform"]

    result = run_case(greets_with_a_user_message.case())
    assert any(e["kind"] == "memory.committed" for e in result.events)
    assert result.report.outcome("M2") == PASS
    assert result.report.outcome("M1") == PASS
    assert result.report.outcome("L1") == PASS


def test_pipecat_speaks_from_tool_passes_black_box_l1_and_expect():
    result = run_case(speaks_from_tool.case())
    assert result.report.outcome("L1") == PASS
    got_audio = earful.expect(
        "user gets audio",
        expect.always(expect.user_speech() >> expect.within(5.0, expect.sink_audible())),
    )
    report = earful.check(result.events, expect=[got_audio])
    assert report.outcome("expect") == PASS


def test_pipecat_side_calls_via_run_inference_and_scratch_context():
    labels: list[str | None] = []

    def bot(llm: LLMService) -> LLMContext:
        async def classify_and_book(params: FunctionCallParams) -> None:
            scratch = LLMContext([{"role": "user", "content": "party of 6"}])
            label = await params.llm.run_inference(
                scratch, system_instruction="Classify as LARGE or SMALL."
            )
            labels.append(label)
            other = LLMContext(
                [
                    {"role": "system", "content": "Scratch frame check."},
                    {"role": "user", "content": "check"},
                ]
            )
            await params.llm.process_frame(LLMContextFrame(other), FrameDirection.DOWNSTREAM)
            await params.result_callback(f"booked {label}")

        llm.register_function("classify_and_book", classify_and_book)
        return LLMContext([{"role": "system", "content": "You take reservations."}])

    def policy(items: list[dict[str, Any]]) -> Reply:
        if any("Classify" in (i.get("text") or "") for i in items):
            return Reply(text="LARGE")
        if any("Scratch frame check" in (i.get("text") or "") for i in items):
            return Reply(text="Checking availability.")
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Your table is booked.")
        return Reply(
            text="One moment.",
            tool_calls=(ToolCall("classify_and_book", '{"party_size": 6}', "c1"),),
        )

    result = run_case(
        Case(
            name="pipecat_side_question",
            bot=bot,
            speeches=[UserSpeech(start=0.5, end=2.0, transcript="Book a table for six.")],
            policy=policy,
        )
    )
    assert labels == ["LARGE"]
    side_reqs = [
        e for e in result.events if e["kind"] == "llm.request" and e["data"].get("side") is True
    ]
    assert len(side_reqs) == 2
    voiced_side = [
        e
        for e in result.events
        if e["kind"] == "tts.synthesized"
        and e["data"]["call"] == side_reqs[1]["data"]["call"]
        and "Checking" in e["data"]["text"]
    ]
    assert len(voiced_side) == 1
    assert result.report.valid
    assert result.report.outcome("M1") == PASS
    assert result.report.outcome("M2") == PASS
    assert result.report.outcome("L1") == PASS


def test_pipecat_tool_raised_with_object_address_has_deterministic_hash():
    class Guest:
        pass

    def bot(llm: LLMService) -> LLMContext:
        async def find_table(params: FunctionCallParams) -> None:
            raise LookupError(f"no table for {Guest()}")

        llm.register_function("find_table", find_table)
        return LLMContext([{"role": "system", "content": "You seat guests."}])

    def policy(items: list[dict[str, Any]]) -> Reply:
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Sorry, there is none.")
        return Reply(text="One moment.", tool_calls=(ToolCall("find_table", "{}", "c1"),))

    case = Case(
        name="pipecat_raises_object_in_message",
        bot=bot,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Please find a table.")],
        policy=policy,
    )
    first = run_case(case)
    second = run_case(case)
    assert first.hash == second.hash
    raised = [e for e in first.events if e["kind"] == "tool.raised"]
    assert len(raised) == 1 and "0x#" in raised[0]["data"]["message"]
