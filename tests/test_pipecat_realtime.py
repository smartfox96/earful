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


def test_pipecat_lifecycle_faults_and_realtime_tts_faults():
    from earful.pipecat import explore
    from earful.pipecat.cases import greeting

    def _cascade_booking(*, keyed: bool = False, **kwargs: Any) -> Case:
        def build(llm: Any) -> LLMContext:
            async def book(params: FunctionCallParams) -> None:
                seats = params.arguments["seats"]
                receipt = await effect(
                    "table",
                    {"seats": seats},
                    key=f"seats-{seats}" if keyed else None,
                )
                await params.result_callback(f"Booked {receipt}.")

            llm.register_function("book", book)
            return LLMContext()

        return Case(
            "pc_cascade_booking",
            build,
            [UserSpeech(0.5, 1.2, "Book a table for two.")],
            ScriptedModel()
            .when(tool_succeeded(), say="Your table is booked.", claims=["table"])
            .otherwise(say="One moment.", call=("book", {"seats": 2})),
            intents=[Intent("table", tools=("book",))],
            **kwargs,
        )

    # 1. user.mid_speech_hangup
    mid_case = greeting()
    mid_case.faults = [Fault("user.mid_speech_hangup", 1)]
    mid = run_case(mid_case)
    assert mid.report.valid
    origin = next(e["t_us"] for e in mid.events if e["kind"] == "user.origin")
    (hangup_ev,) = [e for e in mid.events if e["kind"] == "user.hangup"]
    speech0 = mid_case.speeches[0]
    assert hangup_ev["t_us"] == origin + speech0.start_us + (speech0.end_us - speech0.start_us) // 2
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["source"] == "world"
        and e["data"] == {"of": "user.mid_speech_hangup", "nth": 1, "us": None}
        for e in mid.events
    )

    # 2. client.duplicate_write: plain commits twice (A2=fail), keyed deduplicates (A2=pass)
    dup_plain = run_case(
        _cascade_booking(backend_mode="plain", faults=[Fault("client.duplicate_write", 1, 0.01)])
    )
    assert dup_plain.report.valid
    assert dup_plain.report.results["A2"].outcome == "fail"
    assert sum(e["kind"] == "effect.committed" for e in dup_plain.events) == 2

    dup_keyed = run_case(
        _cascade_booking(
            keyed=True, backend_mode="keyed", faults=[Fault("client.duplicate_write", 1, 0.01)]
        )
    )
    assert dup_keyed.report.valid
    assert dup_keyed.report.results["A2"].outcome == "pass"
    assert sum(e["kind"] == "effect.deduplicated" for e in dup_keyed.events) == 1

    # 3. session.close_with_write_pending
    pending = run_case(
        _cascade_booking(faults=[Fault("session.close_with_write_pending", 1, 0.05)])
    )
    assert pending.report.valid
    (req_ev,) = [e for e in pending.events if e["kind"] == "effect.requested"]
    (commit_ev,) = [e for e in pending.events if e["kind"] == "effect.committed"]
    (inj_ev,) = [
        e
        for e in pending.events
        if e["kind"] == "provider.fault_injected"
        and e["data"]["of"] == "session.close_with_write_pending"
    ]
    assert req_ev["data"]["latency_us"] >= 150_000
    assert req_ev["t_us"] <= inj_ev["t_us"] < commit_ev["t_us"]

    # 4. Pipecat realtime honors tts.drop_word_events, tts.burst, and tts.stall
    for fault in (
        Fault("tts.drop_word_events", 1, 0.1),
        Fault("tts.burst", 1),
        Fault("tts.stall", 1, 0.3),
    ):
        res_rt = run_case(
            Case(
                name=f"pc_rt_{fault.of}",
                entrypoint=_realtime_menu_bot,
                speeches=[UserSpeech(start=0.5, end=1.2, transcript="Tell me the menu.")],
                policy=ScriptedModel().otherwise(say=MENU),
                faults=[fault],
            )
        )
        assert res_rt.report.valid
        assert any(
            e["kind"] == "provider.fault_injected"
            and e["source"] == "world"
            and e["data"]["of"] == fault.of
            for e in res_rt.events
        )

    # 5. explore(..., fault_profile="all") on Pipecat cascade and Pipecat realtime
    cascade_res = explore(_cascade_booking(), variables=(), fault_profile="all")
    cascade_faults = {
        f["of"]
        for cand in cascade_res.tried
        if cand.outcome.ran
        for f in cand.candidate.case["faults"]
    }
    assert {
        "llm.stall",
        "llm.cancelled_stream",
        "llm.tool_only",
        "tts.burst",
        "tts.stall",
        "user.mid_speech_hangup",
        "client.duplicate_write",
        "session.close_with_write_pending",
    } <= cascade_faults

    rt_case = Case(
        name="pc_explore_realtime",
        entrypoint=_realtime_booking_bot,
        speeches=[UserSpeech(start=0.5, end=1.2, transcript="Book a table for two.")],
        policy=ScriptedModel()
        .when(tool_succeeded(), say="Your table is booked.", claims=["book-table"])
        .otherwise(say="One moment.", call=("create_booking", {"guests": 2})),
        intents=[Intent("book-table", tools=("create_booking",))],
        context_policy=ContextPolicy(allow_synthetic_turns=True),
    )
    rt_res = explore(rt_case, variables=(), fault_profile="all")
    rt_faults = {
        f["of"] for cand in rt_res.tried if cand.outcome.ran for f in cand.candidate.case["faults"]
    }
    assert {
        "llm.stall",
        "llm.cancelled_stream",
        "llm.tool_only",
        "tts.drop_word_events",
        "tts.burst",
        "tts.stall",
        "user.mid_speech_hangup",
        "client.duplicate_write",
        "session.close_with_write_pending",
    } <= rt_faults


def test_pipecat_realtime_rt2_rt4_rt5_and_semantic_vad():
    from pipecat.services.openai.realtime import events as rt_events

    from earful.core.search.space import provider_fault_specs
    from earful.scripted.model import Reply, ToolCall

    # RT2: barge-in during ttft before any output emits cancelled response.done & zero phantom items
    def _ttft_barge_policy(items: list[dict[str, Any]]) -> Reply:
        last_user = next(
            (
                i.get("text", "")
                for i in reversed(items)
                if i["type"] == "message" and i.get("role") == "user"
            ),
            "",
        )
        if "Wait" in last_user:
            assert not any(
                i["type"] == "message" and i.get("role") == "assistant" for i in items
            ), f"phantom assistant item leaked before emit: {items}"
            assert not any(i["type"] == "function_call" for i in items), (
                f"phantom function_call leaked before emit: {items}"
            )
            return Reply(text="Cancelled cleanly.")
        return Reply(
            text="Never emitted.",
            tool_calls=(ToolCall("create_booking", '{"guests": 2}'),),
            ttft=0.9,
            duration=1.2,
        )

    rt2_res = run_case(
        Case(
            name="pc_rt2_ttft_barge",
            entrypoint=_realtime_booking_bot,
            speeches=[
                UserSpeech(0.5, 1.0, "Book two."),
                UserSpeech(1.7, 2.2, "Wait cancel that."),
            ],
            policy=_ttft_barge_policy,
        )
    )
    assert rt2_res.report.valid
    assert sum(e["kind"] == "effect.committed" for e in rt2_res.events) == 0

    # RT4 & RT5: sub-threshold 20 ms blip ignored + slow stt_delay does not fire mid-speech
    rt45_res = run_case(
        Case(
            name="pc_rt4_rt5",
            entrypoint=_realtime_menu_bot,
            speeches=[
                UserSpeech(0.10, 0.12, "blip"),
                UserSpeech(0.50, 1.00, "First part", stt_delay=1.1),
                UserSpeech(1.80, 2.50, "and second part."),
            ],
            policy=ScriptedModel().otherwise(say="Got both parts."),
        )
    )
    assert rt45_res.report.valid
    finals = [e["data"]["text"] for e in rt45_res.events if e["kind"] == "user.transcript_final"]
    assert finals == ["First part", "and second part."]
    reqs = [e for e in rt45_res.events if e["kind"] == "llm.request"]
    assert len(reqs) == 1

    # Semantic VAD via SessionProperties ("low" eagerness: 680 ms complete vs 2,450 ms incomplete)
    async def _semantic_bot(transport: Any, _args: Any) -> None:
        props = rt_events.SessionProperties(
            audio=rt_events.AudioConfiguration(
                input=rt_events.AudioInput(
                    turn_detection=rt_events.SemanticTurnDetection(eagerness="low")
                )
            )
        )
        llm = OpenAIRealtimeLLMService(
            api_key="sk-test",
            settings=OpenAIRealtimeLLMService.Settings(session_properties=props),
        )
        context = LLMContext()
        pair = LLMContextAggregatorPair(context)
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        worker = PipelineWorker(pipeline)
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(worker)

    sem_res = run_case(
        Case(
            name="pc_semantic_vad_low",
            entrypoint=_semantic_bot,
            speeches=[
                UserSpeech(0.50, 1.00, "Hello."),
                UserSpeech(3.50, 4.00, "I need a table and"),
            ],
            policy=ScriptedModel().otherwise(say="Okay."),
        )
    )
    assert sem_res.report.valid
    assert sem_res.report.results["L1"].outcome == "pass"
    origin_us = next(e["t_us"] for e in sem_res.events if e["kind"] == "user.origin")
    vad_ends = [e["t_us"] - origin_us for e in sem_res.events if e["kind"] == "user.vad_end"]
    assert vad_ends == [1_680_000, 6_450_000]
    raw_case = {"speeches": [{"start_us": 500_000, "end_us": 1_000_000}]}
    specs = {
        of: us
        for of, _nth, us in provider_fault_specs(
            raw_case, sem_res.events, ("turn.early_eou", "turn.late_eou")
        )
    }
    assert specs["turn.early_eou"] == 180_000
    assert specs["turn.late_eou"] == 7_320_000
