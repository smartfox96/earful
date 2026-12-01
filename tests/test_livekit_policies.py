"""LiveKit tests for ContextPolicy, memory.committed, black-box L1, and earful.expect."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterable
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

import earful
from earful.core.checker import FAIL, PASS, UNOBSERVABLE
from earful.livekit import (
    Case,
    ContextPolicy,
    ScriptedModel,
    UserSpeech,
    expect,
    mark_context,
    run_case,
    user_said,
)


class _WindowedAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You are a host.")

    async def llm_node(self, chat_ctx: Any, tools: Any, model_settings: Any) -> AsyncIterable[Any]:
        recent = chat_ctx.copy()
        recent.truncate(max_items=2)
        async for chunk in lk.Agent.default.llm_node(self, recent, tools, model_settings):
            yield chunk


class _RagSystemAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You are a host.")

    async def on_user_turn_completed(self, turn_ctx: Any, new_message: Any) -> None:
        turn_ctx.add_message(role="system", content="Retrieved policy: open 5pm-10pm.")


class _StallingToolAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You are a host.")

    @lk.function_tool
    async def wait_forever(self) -> str:
        """Hang indefinitely."""
        await asyncio.sleep(3600)
        return "never"


class _MarkedRewriteAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You are a host.")

    async def llm_node(self, chat_ctx: Any, tools: Any, model_settings: Any) -> AsyncIterable[Any]:
        copied = chat_ctx.copy()
        copied.add_message(role="user", content="Synthetic context note.")
        mark_context(copied.items[-1], reason="synthetic_note")
        async for chunk in lk.Agent.default.llm_node(self, copied, tools, model_settings):
            yield chunk


def test_livekit_windowed_agent_passes_with_sliding_context_policy():
    case = Case(
        name="windowed_policy",
        agent=_WindowedAgent,
        speeches=[
            UserSpeech(start=0.5, end=1.5, transcript="One."),
            UserSpeech(start=5.0, end=6.0, transcript="Two."),
            UserSpeech(start=9.5, end=10.5, transcript="Three."),
        ],
        policy=ScriptedModel()
        .when(user_said("Three"), say="Third answer.")
        .when(user_said("Two"), say="Second answer.")
        .otherwise(say="First answer."),
        context_policy=ContextPolicy(window="sliding", min_kept_turns=1),
    )
    result = run_case(case)
    assert any(e["kind"] == "memory.committed" for e in result.events)
    assert result.report.valid
    assert result.report.outcome("M1") == PASS
    assert result.report.outcome("M2") == PASS
    assert result.report.outcome("L1") == PASS


def test_livekit_rag_system_injection_passes_with_zero_config():
    case = Case(
        name="rag_system",
        agent=_RagSystemAgent,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="What are your hours?")],
        policy=ScriptedModel().otherwise(say="We open at five."),
    )
    result = run_case(case)
    assert result.report.outcome("M2") == PASS
    assert result.report.outcome("M1") == PASS


def test_livekit_mark_context_allows_explicit_synthetic_item():
    case = Case(
        name="marked_rewrite",
        agent=_MarkedRewriteAgent,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hi there."),
    )
    result = run_case(case)
    assert result.report.outcome("M2") == PASS
    assert result.report.lost() == []


def test_livekit_hung_turn_is_valid_l1_stalled_not_invalid_run():
    case = Case(
        name="hung_turn",
        agent=_StallingToolAgent,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Check now.")],
        policy=ScriptedModel().otherwise(call=("wait_forever", {})),
        drain_delay=1.0,
        drain_timeout=4.0,
    )
    result = run_case(case)
    assert result.report.valid
    assert result.events[-1]["data"].get("stalled") is True
    assert result.report.outcome("L1") == FAIL
    assert "L1/stalled" in result.report.broken()


def test_livekit_expect_checks_agent_state_on_live_run():
    case = Case(
        name="expect_state",
        agent=lambda: lk.Agent(instructions="You are a host."),
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Hi.")],
        policy=ScriptedModel().otherwise(say="Welcome in."),
    )
    result = run_case(case)
    leaves = earful.expect(
        "leaves thinking",
        expect.always(
            expect.agent_state("thinking") >> expect.within(3.0, ~expect.agent_state("thinking"))
        ),
    )
    report = earful.check(result.events, expect=[leaves])
    assert report.outcome("expect") == PASS
    assert report.outcome("M2") != UNOBSERVABLE


def test_livekit_retrieval_without_policy_reports_undeclared_context_transform():
    from shapes.livekit import retrieval

    strict = dataclasses.replace(retrieval.case(), context_policy=ContextPolicy())
    result = run_case(strict)
    assert result.report.outcome("M1") == UNOBSERVABLE
    assert result.report.outcome("M2") == UNOBSERVABLE
    assert result.report.lost() == [
        "M1/undeclared-context-transform",
        "M2/undeclared-context-transform",
    ]
