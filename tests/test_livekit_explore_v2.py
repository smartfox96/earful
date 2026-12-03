"""LiveKit integration tests for provider faults, metamorphic sweeps, and cross-version diff."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

import earful
from earful import BackendTimeout, cli, expect
from earful.core.predicate import Predicate
from earful.livekit import (
    Case,
    Delay,
    Fault,
    Intent,
    Reply,
    ScriptedModel,
    ToolCall,
    UserSpeech,
    diff,
    effect,
    explore,
    metamorphic,
    run_case,
)
from earful.livekit.cases import LONG_REPLY, barge_in_mid_word


class _DummyTurnDetector:
    model = "dummy-turn"
    provider = "dummy"

    async def unlikely_threshold(self, language: Any = None) -> float | None:
        return 0.5

    async def supports_language(self, language: Any = None) -> bool:
        return True

    async def predict_end_of_turn(self, chat_ctx: Any, *, timeout: float | None = None) -> float:
        return 1.0


def test_metamorphic_noise_invariance_catches_and_shrinks_false_pause():
    # Red: sink_can_pause=True pauses audio for sub-threshold wordless noise (< 500ms).
    case = barge_in_mid_word()
    case.speeches = [UserSpeech(start=0.5, end=2.5, transcript="Tell me about the menu.")]
    case.sink_can_pause = True

    report = earful.metamorphic(case, relations=("noise-invariance",), max_runs=40)
    assert not report.passed
    assert report.predicates() == [Predicate("METAMORPHIC", "noise-invariance")]
    finding = report.failures[0]
    assert any("paused playout" in reason for reason in finding.reasons)
    assert finding.minimal is not None
    assert len(finding.minimal["speeches"]) == 2
    assert any(s["transcript"] == "" for s in finding.minimal["speeches"])

    # Green control: with sink_can_pause=False and allow_interruptions=False, noise does not pause.
    clean = barge_in_mid_word()
    clean.speeches = [UserSpeech(start=0.5, end=2.5, transcript="Tell me about the menu.")]
    clean.sink_can_pause = False
    clean.allow_interruptions = False
    clean_report = metamorphic(clean, relations=("noise-invariance",), max_runs=20)
    assert clean_report.passed


def test_livekit_provider_faults_and_upstream_issue_shapes():
    # 1. Late EOU via ScriptedTurnDetector on an unmodified entrypoint (red vs green).
    async def turn_entrypoint(ctx: Any) -> None:
        await ctx.connect()
        session: Any = lk.AgentSession(
            turn_detection=_DummyTurnDetector(),
            min_endpointing_delay=0.3,
            max_endpointing_delay=2.5,
            preemptive_generation=False,
        )
        await session.start(lk.Agent(instructions="Helpful host."), room=ctx.room)

    fast_reply = expect(
        "fast_turn_commit",
        expect.always(expect.event("user.vad_end") >> expect.within(0.8, expect.model_call())),
    )

    base_eou = Case(
        name="base_eou",
        entrypoint=turn_entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hi there!"),
    )
    res_base = run_case(base_eou)
    base_req_t = next(e["t_us"] for e in res_base.events if e["kind"] == "llm.request")

    red_eou = Case(
        name="late_eou_red",
        entrypoint=turn_entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hi there!"),
        faults=[Fault("turn.late_eou", 1, 1.0)],
    )
    res_red = run_case(red_eou)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "turn.late_eou"
        for e in res_red.events
    )
    assert res_red.events[-1]["data"].get("unapplied", []) == []
    assert fast_reply.evaluate(res_red.events).outcome == "fail"
    # turn.late_eou delays EOU by ~us (1.0 s), not jumping to max_endpointing_delay (2.5 s).
    red_req_t = next(e["t_us"] for e in res_red.events if e["kind"] == "llm.request")
    assert 900_000 <= red_req_t - base_req_t <= 1_300_000

    green_eou = Case(
        name="early_eou_green",
        entrypoint=turn_entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hi there!"),
        faults=[Fault("turn.early_eou", 1, 0.1)],
    )
    res_green = run_case(green_eou)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "turn.early_eou"
        for e in res_green.events
    )
    assert fast_reply.evaluate(res_green.events).outcome == "pass"
    # turn.early_eou actually shortens vad_end and commits earlier than baseline.
    green_req_t = next(e["t_us"] for e in res_green.events if e["kind"] == "llm.request")
    assert green_req_t < base_req_t

    # 2. STT trailing_interim and revise faults fire cleanly with zero unapplied.
    stt_case = Case(
        name="stt_faults",
        agent=lambda: lk.Agent(instructions="Host."),
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Tell me the specials.")],
        policy=ScriptedModel().otherwise(say="Today we have soup."),
        faults=[
            Fault("stt.revise", 1, 0.25),
            Fault("stt.trailing_interim", 1, 0.2),
        ],
    )
    res_stt = run_case(stt_case)
    injected = {e["data"]["of"] for e in res_stt.events if e["kind"] == "provider.fault_injected"}
    assert {"stt.revise", "stt.trailing_interim"} <= injected
    assert res_stt.events[-1]["data"].get("unapplied", []) == []

    # 3. Stuck-thinking / silent agent stall (red) vs speaking agent (green).
    class SilentLLMNodeAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Silent.")

        async def llm_node(self, chat_ctx: Any, tools: Any, model_settings: Any) -> Any:
            if False:
                yield ""

    red_silent = Case(
        name="silent_llm_node",
        agent=SilentLLMNodeAgent,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Are you there?")],
        policy=ScriptedModel().otherwise(say="Yes."),
    )
    res_silent = run_case(red_silent)
    assert res_silent.report.results["L1"].outcome == "fail"

    green_speaking = Case(
        name="speaking_agent",
        agent=lambda: lk.Agent(instructions="Host."),
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Are you there?")],
        policy=ScriptedModel().otherwise(say="Yes, I am here."),
    )
    res_ok = run_case(green_speaking)
    assert res_ok.report.results["L1"].outcome == "pass"


def test_livekit_tts_reconnect_delay_and_provider_fault_profile():
    # Red: tts.reconnect_delay stalls recovery of the reply after interruption.
    red = barge_in_mid_word()
    red.faults.append(Fault("tts.reconnect_delay", 1, 1.5))
    res_red = run_case(red)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "tts.reconnect_delay"
        for e in res_red.events
    )
    assert res_red.events[-1]["data"].get("unapplied", []) == []

    fast_second_reply = expect(
        "fast_recovery",
        expect.always(
            expect.event("user.transcript_final", speech=1)
            >> expect.within(1.5, expect.sink_audible())
        ),
    )
    assert fast_second_reply.evaluate(res_red.events).outcome == "fail"

    green = barge_in_mid_word()
    res_green = run_case(green)
    assert fast_second_reply.evaluate(res_green.events).outcome == "pass"

    # explore(..., fault_profile="providers") injects provider faults cleanly.
    small = Case(
        name="provider_profile_probe",
        agent=lambda: lk.Agent(instructions="Host."),
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Welcome."),
    )
    explored = explore(small, workers=0, variables=(), fault_profile="providers", max_runs=10)
    assert explored.runs >= 2


def test_livekit_metamorphic_retry_idempotency():
    class RetryAgent(lk.Agent):
        def __init__(self, *, use_key: bool) -> None:
            super().__init__(instructions="Payments.")
            self._use_key = use_key

        @lk.function_tool
        async def charge(self, amount: int) -> str:
            """Charge amount.

            Args:
                amount: Dollars
            """
            key = f"charge-{amount}" if self._use_key else None
            try:
                return await effect("charge", {"amount": amount}, key=key, latency=0.1)
            except BackendTimeout:
                return await effect("charge", {"amount": amount}, key=key, latency=0.1)

    def _case(use_key: bool) -> Case:
        def _policy(items: list[dict[str, Any]]) -> Reply:
            if any(i["type"] == "function_call_output" for i in items):
                return Reply(text="Charged.")
            return Reply(text="Charging.", tool_calls=(ToolCall("charge", '{"amount": 25}'),))

        return Case(
            name=f"retry_{use_key}",
            agent=lambda: RetryAgent(use_key=use_key),
            speeches=[UserSpeech(start=0.5, end=1.5, transcript="Charge twenty five.")],
            policy=_policy,
            intents=[Intent("charge", tools=("charge",))],
            backend_mode="keyed",
            delays=[Delay("backend.latency", 1, 0.2)],
        )

    rep_bad = metamorphic(_case(use_key=False), relations=("retry-idempotency",), max_runs=25)
    assert not rep_bad.passed
    assert rep_bad.predicates() == [Predicate("METAMORPHIC", "retry-idempotency")]

    rep_good = metamorphic(_case(use_key=True), relations=("retry-idempotency",), max_runs=25)
    assert rep_good.passed


def test_livekit_in_process_diff():
    a = Case(
        name="host_a",
        agent=lambda: lk.Agent(instructions="Host A."),
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Good morning."),
    )
    b = Case(
        name="host_b",
        agent=lambda: lk.Agent(instructions="Host B."),
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say=LONG_REPLY),
    )
    res = diff(a, b, aspects=("spoken",), variables=(), max_runs=10)
    assert res.diverged
    assert any(d.aspect == "spoken" for d in res.differences)


def test_cli_cross_venv_diff_finds_and_shrinks_3702(capsys):
    root = Path(__file__).resolve().parent.parent
    py_old = root / ".venvs" / "lk-1.6.5" / "bin" / "python"
    py_new = root / ".venvs" / "lk-1.6.6" / "bin" / "python"
    if not (py_old.exists() and py_new.exists()):
        pytest.skip("requires .venvs/lk-1.6.5 and .venvs/lk-1.6.6")

    rc = cli.main(
        [
            "diff",
            "earful.livekit.cases:book_then_interrupt",
            "--env-a",
            str(py_old),
            "--env-b",
            str(py_new),
            "--workers",
            "2",
            "--max-runs",
            "40",
            "--json",
        ]
    )
    assert rc == cli.BROKEN
    payload = json.loads(capsys.readouterr().out)
    assert payload["diverged"] is True
    assert payload["label_a"] == "livekit-agents 1.6.5"
    assert payload["label_b"] == "livekit-agents 1.6.6"
    assert any(d["aspect"] == "effects" for d in payload["differences"])
    assert payload["minimal_case"] is not None
    assert payload["windows"]
