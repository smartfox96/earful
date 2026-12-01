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


def test_m1_cross_agent_drop_from_commit_and_final_history_fails_rule_2():
    import copy

    from shapes.livekit import hands_off_with_update_agent

    result = run_case(hands_off_with_update_agent.case())
    assert result.report.outcome("M1") == PASS

    tampered = []
    for event in copy.deepcopy(result.events):
        if event["kind"] == "memory.committed":
            parts = event["data"]["item"].get("parts", ())
            if any(p.get("call") == 2 for p in parts):
                continue
        if event["kind"] == "history.final":
            event["data"]["items"] = [
                item
                for item in event["data"]["items"]
                if not any(p.get("call") == 2 for p in item.get("parts", ()))
            ]
        tampered.append(event)
    for seq, event in enumerate(tampered):
        event["seq"] = seq

    report = earful.check(tampered)
    assert report.valid
    assert report.outcome("M1") == FAIL
    assert "M1/rule 2" in report.broken()


def test_fresh_handoff_via_update_agent_respects_context_policy():
    from earful.livekit import Reply, ToolCall

    class Billing(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are the billing agent.")

        async def on_enter(self) -> None:
            self.session.generate_reply()

    class FrontDesk(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are the front desk.")

        @lk.function_tool
        async def to_billing(self, context: lk.RunContext) -> str:
            """Move to billing with a fresh context."""
            context.session.update_agent(Billing())
            return "moved"

    def policy(items: list[dict[str, Any]]) -> Reply:
        if any(
            "billing agent" in (i.get("text") or "") for i in items if i.get("role") == "system"
        ):
            users = [i.get("text") or "" for i in items if i.get("role") == "user"]
            if any("invoice" in u for u in users):
                return Reply(text="Invoice seven is paid.")
            return Reply(text="Billing here.")
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Transferring you.")
        return Reply(text="One moment.", tool_calls=(ToolCall("to_billing", "{}"),))

    strict = Case(
        name="fresh_update_agent_strict",
        agent=FrontDesk,
        speeches=[
            UserSpeech(start=0.5, end=1.5, transcript="Billing please."),
            UserSpeech(start=8.0, end=9.5, transcript="Is invoice seven paid?"),
        ],
        policy=policy,
    )
    strict_res = run_case(strict)
    assert strict_res.report.valid
    assert strict_res.report.broken() == []
    assert strict_res.report.lost() == ["M1/handoff-context", "M2/handoff-context"]

    allowed = dataclasses.replace(strict, context_policy=ContextPolicy(handoff="fresh_allowed"))
    allowed_res = run_case(allowed)
    assert allowed_res.report.valid
    assert allowed_res.report.outcome("M1") == PASS
    assert allowed_res.report.outcome("M2") == PASS
    assert allowed_res.report.outcome("L1") == PASS

    import copy

    class SilentBilling(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are the billing agent.")

    class SilentFrontDesk(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are the front desk.")

        @lk.function_tool
        async def to_billing(self, context: lk.RunContext) -> str:
            """Move to billing silently with a fresh context."""
            context.session.update_agent(SilentBilling())
            return "moved"

    silent_res = run_case(
        Case(
            name="silent_fresh_update_agent",
            agent=SilentFrontDesk,
            speeches=strict.speeches,
            policy=policy,
            context_policy=ContextPolicy(handoff="fresh_allowed"),
        )
    )
    assert silent_res.report.valid
    assert silent_res.report.outcome("M2") == PASS

    tampered = copy.deepcopy(silent_res.events)
    billing_seq = next(
        e["seq"]
        for e in tampered
        if e["kind"] == "llm.request" and e["data"].get("agent") == "SilentBilling"
    )
    for event in tampered:
        if event["seq"] >= billing_seq:
            event["t_us"] += 2_000_001
        if event["seq"] == billing_seq:
            event["data"]["items"] = [
                it for it in event["data"]["items"] if it.get("role") != "user"
            ]
    dropped_report = earful.check(tampered)
    assert dropped_report.valid
    assert dropped_report.outcome("M2") == FAIL
    assert "M2/rule b" in dropped_report.broken()


def test_session_say_in_on_exit_during_update_agent_passes_m1():
    from earful.livekit import Reply, ToolCall

    class Billing(lk.Agent):
        def __init__(self, chat_ctx: Any = None) -> None:
            super().__init__(instructions="You are the billing agent.", chat_ctx=chat_ctx)

        async def on_enter(self) -> None:
            self.session.generate_reply()

    class FrontDesk(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are the front desk.")

        async def on_exit(self) -> None:
            await self.session.say("Transferring you now.")

        @lk.function_tool
        async def to_billing(self, context: lk.RunContext) -> str:
            """Move to billing."""
            context.session.update_agent(Billing(chat_ctx=self.chat_ctx))
            return "moved"

    def policy(items: list[dict[str, Any]]) -> Reply:
        if any(
            "billing agent" in (i.get("text") or "") for i in items if i.get("role") == "system"
        ):
            return Reply(text="Billing here.")
        if any(i["type"] == "function_call_output" for i in items):
            return Reply(text="Done.")
        return Reply(text="One moment.", tool_calls=(ToolCall("to_billing", "{}"),))

    result = run_case(
        Case(
            name="say_in_on_exit_update_agent",
            agent=FrontDesk,
            speeches=[
                UserSpeech(start=0.5, end=1.5, transcript="Billing please."),
                UserSpeech(start=8.0, end=9.0, transcript="Thanks."),
            ],
            policy=policy,
        )
    )
    direct = [
        e["data"]
        for e in result.events
        if e["kind"] == "tts.synthesized" and e["data"]["call"] is None
    ]
    assert direct and direct[0].get("agent") == "FrontDesk"
    assert result.report.valid
    assert result.report.outcome("M1") == PASS
    assert result.report.outcome("M2") == PASS
    assert result.report.outcome("L1") == PASS
