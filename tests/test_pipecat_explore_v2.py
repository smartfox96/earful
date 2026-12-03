"""Pipecat integration tests for provider faults, metamorphic sweeps, and differential search."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.audio.turn.base_turn_analyzer import (
    BaseTurnAnalyzer,
    BaseTurnParams,
    EndOfTurnState,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.turns.user_start.transcription_user_turn_start_strategy import (
    TranscriptionUserTurnStartStrategy,
)
from pipecat.turns.user_start.vad_user_turn_start_strategy import (
    VADUserTurnStartStrategy,
)
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies

import earful
from earful import BackendTimeout, expect
from earful.pipecat import (
    Case,
    Delay,
    Ends,
    Fault,
    Intent,
    ScriptedModel,
    UserSpeech,
    diff,
    effect,
    explore,
    metamorphic,
    run_case,
    tool_succeeded,
)
from earful.pipecat.cases import MENU, barge_in_mid_word, greeting, own_pipeline, reserve_table


def test_metamorphic_noise_invariance_catches_and_shrinks_cough_during_tool_call():
    # Sub-threshold noise (< min_interruption_duration_us = 200 ms on Pipecat) must NOT cause
    # a real VAD barge-in interruption on reserve_table().
    case = reserve_table()
    case.delays.append(Delay("backend.latency", 1, 1.0))

    report = earful.metamorphic(case, relations=("noise-invariance",), max_runs=40)
    assert report.passed

    # Green control: transcription-gated turn start + non-cancellable tool ignores wordless noise.
    async def _resilient_entrypoint(transport: Any, _args: Any) -> None:
        llm = OpenAILLMService(api_key="sk-test")

        async def book(params: FunctionCallParams) -> None:
            await asyncio.sleep(0.3)
            receipt = await effect("book", dict(params.arguments))
            await params.result_callback(f"Booked {receipt}.")

        llm.register_function("book", book, cancel_on_interruption=False)
        turns = UserTurnStrategies(
            start=[TranscriptionUserTurnStartStrategy()],
            stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.6)],
        )
        pair = LLMContextAggregatorPair(
            LLMContext(), user_params=LLMUserAggregatorParams(user_turn_strategies=turns)
        )
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        task = PipelineTask(pipeline)
        runner = PipelineRunner(handle_sigint=False)
        await runner.run(task)

    green = Case(
        name="resilient_tool",
        entrypoint=_resilient_entrypoint,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Book a table.")],
        policy=ScriptedModel()
        .when(tool_succeeded(), say="Done.")
        .otherwise(say="Working.", call=("book", {"n": 2})),
        intents=[Intent("book", tools=("book",))],
    )
    green_report = metamorphic(green, relations=("noise-invariance",), max_runs=25)
    assert green_report.passed


def test_pipecat_provider_fault_stt_trailing_interim_red_and_green():
    # Red: trailing interim arrives during bot speech with use_interim=True,
    # triggering a false InterruptionFrame that cuts off the reply mid-sentence.
    def _long_own_pipeline(*, use_interim: bool) -> Case:
        def _pipe(ends: Ends) -> list[Any]:
            turns = UserTurnStrategies(
                start=[
                    VADUserTurnStartStrategy(),
                    TranscriptionUserTurnStartStrategy(use_interim=use_interim),
                ],
                stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.6)],
            )
            params = LLMUserAggregatorParams(user_turn_strategies=turns, empty_user_turn=None)
            pair = LLMContextAggregatorPair(ends.context, user_params=params)
            return [
                ends.input,
                ends.stt,
                pair.user(),
                ends.llm,
                ends.tts,
                ends.output,
                pair.assistant(),
            ]

        return Case(
            name=f"trailing_interim_{use_interim}",
            bot=lambda _llm: LLMContext(),
            pipeline=_pipe,
            speeches=[UserSpeech(start=0.5, end=1.5, transcript="Tell me the full menu.")],
            policy=ScriptedModel().otherwise(say=MENU),
            user_speech_timeout=0.6,
            faults=[Fault("stt.trailing_interim", 1, 2.0)],
        )

    no_spurious_cut = expect(
        "no_spurious_cut",
        expect.never(expect.event("playout.finished", interrupted=True)),
    )

    res_red = run_case(_long_own_pipeline(use_interim=True))
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "stt.trailing_interim"
        for e in res_red.events
    )
    assert res_red.events[-1]["data"].get("unapplied", []) == []
    assert no_spurious_cut.evaluate(res_red.events).outcome == "fail"

    res_green = run_case(_long_own_pipeline(use_interim=False))
    assert no_spurious_cut.evaluate(res_green.events).outcome == "pass"


def test_pipecat_provider_fault_tts_drop_word_events_red_and_green():
    # Red: dropping word timestamps after 0.1s causes M1 failure on interrupted speech.
    red = barge_in_mid_word()
    red.speeches[1] = UserSpeech(start=5.5, end=6.5, transcript="Stop.")
    red.faults.append(Fault("tts.drop_word_events", 1, 0.1))
    res_red = run_case(red)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "tts.drop_word_events"
        for e in res_red.events
    )
    assert res_red.events[-1]["data"].get("unapplied", []) == []
    assert res_red.report.results["M1"].outcome == "fail"

    # Green control: full word timestamps pass M1 cleanly.
    green = barge_in_mid_word()
    green.speeches[1] = UserSpeech(start=5.5, end=6.5, transcript="Stop.")
    res_green = run_case(green)
    assert res_green.report.results["M1"].outcome == "pass"


def test_pipecat_provider_fault_tts_reconnect_delay_red_and_green():
    # A 2.0 s TTS reconnect stall after interruption does NOT block InterruptionFrame (L2 passes),
    # and instead delays the next synthesized reply by 2.0 s.
    red = barge_in_mid_word()
    red.faults.append(Fault("tts.reconnect_delay", 1, 2.0))
    res_red = run_case(red)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "tts.reconnect_delay"
        for e in res_red.events
    )
    assert res_red.events[-1]["data"].get("unapplied", []) == []
    assert res_red.report.results["L2"].outcome == "pass"

    green = barge_in_mid_word()
    res_green = run_case(green)
    assert res_green.report.results["L2"].outcome == "pass"

    red_starts = [e["t_us"] for e in res_red.events if e["kind"] == "playout.started"]
    green_starts = [e["t_us"] for e in res_green.events if e["kind"] == "playout.started"]
    assert len(red_starts) >= 2 and len(green_starts) >= 2
    assert red_starts[1] - green_starts[1] >= 1_900_000


def test_pipecat_stt_revise_and_turn_analyzer_faults():
    # stt.revise fires cleanly on own_pipeline.
    rev = own_pipeline()
    rev.faults.append(Fault("stt.revise", 1, 0.2))
    res_rev = run_case(rev)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "stt.revise"
        for e in res_rev.events
    )
    assert res_rev.events[-1]["data"].get("unapplied", []) == []

    # turn.late_eou perturbs ScriptedTurnAnalyzer in an unmodified entrypoint.
    class _DummyAnalyzer(BaseTurnAnalyzer):
        def __init__(self) -> None:
            super().__init__()
            self._params = BaseTurnParams()

        @property
        def speech_triggered(self) -> bool:
            return False

        @property
        def params(self) -> BaseTurnParams:
            return self._params

        def append_audio(self, buffer: bytes, is_speech: bool) -> EndOfTurnState:
            return EndOfTurnState.INCOMPLETE

        async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, Any]:
            return EndOfTurnState.COMPLETE, None

        def clear(self) -> None:
            pass

    async def run_bot(transport: Any, _args: Any) -> None:
        llm = OpenAILLMService(api_key="sk-test", model="gpt-4o-mini")
        turns = UserTurnStrategies(
            start=[VADUserTurnStartStrategy()],
            stop=[TurnAnalyzerUserTurnStopStrategy(turn_analyzer=_DummyAnalyzer())],
        )
        pair = LLMContextAggregatorPair(
            LLMContext(), user_params=LLMUserAggregatorParams(user_turn_strategies=turns)
        )
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        task = PipelineTask(pipeline)
        runner = PipelineRunner(handle_sigint=False)
        await runner.run(task)

    fast_commit = expect(
        "fast_turn_commit",
        expect.always(expect.event("user.vad_end") >> expect.within(0.5, expect.model_call())),
    )

    red_turn = Case(
        name="turn_analyzer_late_eou",
        entrypoint=run_bot,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hi!"),
        faults=[Fault("turn.late_eou", 1, 1.0)],
    )
    res_late = run_case(red_turn)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "turn.late_eou"
        for e in res_late.events
    )
    assert fast_commit.evaluate(res_late.events).outcome == "fail"

    green_turn = Case(
        name="turn_analyzer_early_eou",
        entrypoint=run_bot,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Hi!"),
        faults=[Fault("turn.early_eou", 1, 0.1)],
    )
    res_early = run_case(green_turn)
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "turn.early_eou"
        for e in res_early.events
    )
    assert fast_commit.evaluate(res_early.events).outcome == "pass"


def test_pipecat_provider_fault_profile_retry_and_in_process_diff():
    # Provider fault profile explores cleanly on greeting.
    explored = explore(greeting(), workers=0, variables=(), fault_profile="providers", max_runs=10)
    assert explored.runs >= 2

    # Keyed retry idempotency: buggy retry without key fails, keyed retry passes.
    def _retry_case(use_key: bool) -> Case:
        def _bot(llm: LLMService) -> LLMContext:
            async def pay(params: FunctionCallParams) -> None:
                key = "pay-1" if use_key else None
                try:
                    receipt = await effect("pay", {"amount": 10}, key=key, latency=0.1)
                except BackendTimeout:
                    receipt = await effect("pay", {"amount": 10}, key=key, latency=0.1)
                await params.result_callback(f"Paid {receipt}")

            llm.register_function("pay", pay)
            return LLMContext()

        return Case(
            name=f"pc_retry_{use_key}",
            bot=_bot,
            speeches=[UserSpeech(start=0.5, end=1.2, transcript="Pay ten dollars.")],
            policy=ScriptedModel()
            .when(tool_succeeded(), say="Paid.")
            .otherwise(say="Processing.", call=("pay", {})),
            intents=[Intent("pay", tools=("pay",))],
            backend_mode="keyed",
            delays=[Delay("backend.latency", 1, 0.2)],
        )

    assert not metamorphic(_retry_case(False), relations=("retry-idempotency",), max_runs=25).passed
    assert metamorphic(_retry_case(True), relations=("retry-idempotency",), max_runs=25).passed

    # In-process diff catches spoken divergence.
    a = greeting()
    b = greeting()
    b.policy = ScriptedModel().otherwise(say="Good evening.")
    res = diff(a, b, aspects=("spoken",), variables=(), max_runs=10)
    assert res.diverged
    assert any(d.aspect == "spoken" for d in res.differences)
