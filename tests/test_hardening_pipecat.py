"""Pre-Phase 7 hardening regression tests for Pipecat (Bugs #2, #4, #5, #6, #14)."""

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

from earful.pipecat import (
    Case,
    Fault,
    Intent,
    ScriptedModel,
    UserSpeech,
    run_case,
    tool_failed,
    tool_succeeded,
)
from earful.pipecat import scenario as pc_scenario


def test_pipecat_realtime_trailing_noise_and_tool_error_is_error_and_m2():
    # Bugs #2 & #4: trailing noise merged into a VAD segment still responds; a raising realtime
    # tool records is_error=True in llm.request & history.final (fixing tool_failed()/A3);
    # post-tool _reset_conversation wrapper does not fail M2 and keeps last_user_turn real.
    seen_last_user: list[str | None] = []
    calls_made = 0

    async def _entry(transport: Any, _args: Any) -> None:
        llm = OpenAIRealtimeLLMService(api_key="sk-test")

        async def charge_card(params: FunctionCallParams) -> None:
            nonlocal calls_made
            calls_made += 1
            raise RuntimeError("card declined")

        llm.register_function("charge_card", charge_card)
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))

    def _saw_real_user(ctx: Any) -> bool:
        seen_last_user.append(ctx.last_user_turn)
        return tool_failed()(ctx)

    res = run_case(
        Case(
            name="pc_rt_tool_error_and_noise",
            entrypoint=_entry,
            speeches=[
                UserSpeech(0.5, 1.1, "Charge my card."),
                UserSpeech(1.2, 1.25, ""),  # within 200 ms vad_stop_secs -> merges into segment
            ],
            policy=ScriptedModel()
            .when(_saw_real_user, say="Sorry, your card was declined.")
            .when(tool_succeeded(), say="Payment succeeded.", claims=["charge"])
            .when(lambda _ctx: calls_made >= 1, say="Missing tool output.")
            .otherwise(say="Trying now.", call=("charge_card", {"amount": 20})),
            intents=[Intent("charge", tools=("charge_card",))],
        )
    )
    assert res.report.valid, res.report.invalid
    assert res.report.results["M2"].outcome == "pass"
    # tool_failed() matched so the model declined instead of claiming "charge" (no A3 violation).
    assert res.report.results["A3"].outcome != "fail"
    assert any(
        "Sorry, your card was declined." in e["data"].get("text", "")
        for e in res.events
        if e["kind"] == "llm.response"
    )
    # Second model call saw is_error=True and real last_user_turn (not Pipecat's JSON dump).
    reqs = [e["data"]["items"] for e in res.events if e["kind"] == "llm.request"]
    assert len(reqs) >= 2
    assert any(
        item.get("type") == "function_call_output" and item.get("is_error") is True
        for item in reqs[-1]
    )
    final_items = next(e["data"]["items"] for e in res.events if e["kind"] == "history.final")
    assert any(
        item.get("type") == "function_call_output" and item.get("is_error") is True
        for item in final_items
    )
    assert "Charge my card." in seen_last_user
    assert all(t is None or "previously saved conversation" not in t for t in seen_last_user)


def test_pipecat_realtime_reconnect_delay_not_absorbed_by_pacer():
    # Bug #5: reconnect_delay (0.15 s) <= tts_ttfb (0.4 s) must still delay the next audio.
    async def _entry(transport: Any, _args: Any) -> None:
        llm = OpenAIRealtimeLLMService(api_key="sk-test")
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))

    def _case(with_reconnect: bool, barge_at: float = 2.2) -> Case:
        return Case(
            name="pc_rt_reconnect",
            entrypoint=_entry,
            speeches=[
                UserSpeech(0.5, 1.0, "Tell me the specials."),
                UserSpeech(barge_at, barge_at + 0.6, "Stop now."),
            ],
            policy=ScriptedModel().otherwise(
                say="Today we have tomato soup and roasted chicken with garlic herbs."
            ),
            tts_ttfb=0.4,
            faults=[Fault("tts.reconnect_delay", 1, 0.15)] if with_reconnect else [],
        )

    for barge_at in (2.2, 3.6):
        base = run_case(_case(False, barge_at))
        delayed = run_case(_case(True, barge_at))
        assert any(
            e["kind"] == "provider.fault_injected" and e["data"]["of"] == "tts.reconnect_delay"
            for e in delayed.events
        )
        base_starts = [e["t_us"] for e in base.events if e["kind"] == "playout.started"]
        del_starts = [e["t_us"] for e in delayed.events if e["kind"] == "playout.started"]
        assert len(base_starts) >= 2 and len(del_starts) >= 2
        assert del_starts[0] == base_starts[0]
        assert del_starts[1] - base_starts[1] >= 140_000


def test_pipecat_hangup_cleanup_post_ready_exception_and_tts_synthesis_rate():
    # Bug #6e: hangup cancels ScriptedUser/ScriptedSTT cleanly without pending tasks,
    # and post-ready entrypoint exceptions are captured in app.raised instead of crashing drive().
    def _bot(llm: Any) -> LLMContext:
        return LLMContext()

    hung = run_case(
        Case(
            name="pc_hangup_clean",
            bot=_bot,
            speeches=[UserSpeech(0.5, 1.0, "Hello.")],
            policy=ScriptedModel().otherwise(say="Welcome to our service today."),
            hangup=1.2,
        )
    )
    assert hung.report.valid, hung.report.invalid
    assert not hung.report.pending

    async def _post_ready_crash(transport: Any, _args: Any) -> None:
        from pipecat.services.openai.llm import OpenAILLMService

        llm = OpenAILLMService(api_key="sk-test")
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(PipelineWorker(pipeline))
        raise RuntimeError("post-run cleanup exploded")

    crashed = run_case(
        Case(
            name="pc_post_ready_crash",
            entrypoint=_post_ready_crash,
            speeches=[UserSpeech(0.5, 1.0, "Hello.")],
            policy=ScriptedModel().otherwise(say="Hi."),
        ),
        require_valid=False,
    )
    assert not crashed.report.valid
    assert any(
        e["kind"] == "app.raised"
        and e["data"]["where"] == "entrypoint"
        and "post-run cleanup exploded" in e["data"]["message"]
        for e in crashed.events
    )

    # Bug #14c: tts_synthesis_rate round-trips on Pipecat when non-default, omitted when 2.0.
    default_case = Case(
        name="pc_rate",
        bot=_bot,
        speeches=[UserSpeech(0.5, 1.0, "Hello.")],
        policy=ScriptedModel().otherwise(say="Hi."),
    )
    default_data = pc_scenario.describe(default_case, pc_scenario.INLINE)
    assert "tts_synthesis_rate" not in default_data["settings"]

    custom_case = Case(
        name="pc_rate_custom",
        bot=_bot,
        speeches=[UserSpeech(0.5, 1.0, "Hello.")],
        policy=ScriptedModel().otherwise(say="Hi."),
        tts_synthesis_rate=1.5,
    )
    custom_data = pc_scenario.describe(custom_case, pc_scenario.INLINE)
    assert custom_data["settings"]["tts_synthesis_rate"] == 1.5
    rebuilt = pc_scenario.build(custom_data, make=lambda: default_case)
    assert rebuilt.tts_synthesis_rate == 1.5


def test_pipecat_task_and_observer_exceptions_are_observed():
    from pipecat.observers.base_observer import BaseObserver, FramePushed
    from pipecat.services.openai.llm import OpenAILLMService

    class BoomObserver(BaseObserver):
        def __init__(self) -> None:
            super().__init__()
            self._fired = False

        async def on_push_frame(self, data: FramePushed) -> None:
            if not self._fired:
                self._fired = True
                raise RuntimeError("observer exploded")

    async def entry(transport: Any, _args: Any) -> None:
        llm = OpenAILLMService(api_key="sk-test")
        pair = LLMContextAggregatorPair(LLMContext())
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        worker = PipelineWorker(pipeline, observers=[BoomObserver()])

        @worker.event_handler("on_pipeline_started")
        async def _started(_w: Any, _f: Any) -> None:
            async def bg() -> None:
                raise ValueError("pipecat task exploded")

            worker.create_task(bg(), name="bg_boom")

        runner = WorkerRunner(handle_sigint=False)
        await runner.run(worker)

    result = run_case(
        Case(
            name="pc_obs_task_boom",
            entrypoint=entry,
            speeches=[UserSpeech(0.5, 1.0, "Hello.")],
            policy=ScriptedModel().otherwise(say="Hi."),
        ),
        require_valid=False,
    )
    assert not result.report.valid
    raised = [e["data"] for e in result.events if e["kind"] == "app.raised"]
    assert any(
        "observer exploded" in item["message"] and item["error"] == "RuntimeError"
        for item in raised
    ), raised
    assert any(
        "pipecat task exploded" in item["message"] and item["error"] == "ValueError"
        for item in raised
    ), raised
