"""Pipecat tests for ContextPolicy, memory.committed, black-box L1, and earful.expect."""

from __future__ import annotations

import pytest

pytest.importorskip("pipecat")

from shapes.pipecat import greets_with_a_user_message, speaks_from_tool

import earful
from earful.core.checker import PASS, UNOBSERVABLE
from earful.pipecat import ContextPolicy, expect, run_case


def test_pipecat_greets_with_user_message_passes_when_synthetic_turns_declared():
    strict = run_case(greets_with_a_user_message.case())
    assert strict.report.outcome("M2") == UNOBSERVABLE
    assert strict.report.lost() == ["M2/undeclared-context-transform"]

    declared = greets_with_a_user_message.case()
    declared.context_policy = ContextPolicy(allow_synthetic_turns=True)
    result = run_case(declared)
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
