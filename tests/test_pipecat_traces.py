"""Pipecat adapter equivalence tests against canonical real-provider traces."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("pipecat")

from pipecat.frames.frames import TTSAudioRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.services.llm_service import FunctionCallParams
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.workers.runner import WorkerRunner
from provider_traces import (
    CHAT_COMPLETIONS_LLM_TRACE,
    OPENAI_GA_REALTIME_TRACE,
    SILERO_VAD_TRACE,
    STREAMING_STT_TRACE,
    STREAMING_TTS_TRACE,
    assert_usage_consistent,
    is_subsequence,
)

from earful import ContextPolicy
from earful.core.ledger import Ledger
from earful.core.timebase import to_us
from earful.pipecat import (
    Case,
    Intent,
    ScriptedModel,
    UserSpeech,
    effect,
    run_case,
    tool_succeeded,
)
from earful.pipecat.voice import StampedTTS
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.model import Replies


def test_pipecat_vad_stt_llm_tts_match_canonical_traces():
    # 1. Silero VAD + Streaming STT + Chat Completions LLM trace end-to-end
    vad_trace = SILERO_VAD_TRACE
    stt_trace = STREAMING_STT_TRACE
    llm_trace = CHAT_COMPLETIONS_LLM_TRACE

    def _build(llm: Any) -> LLMContext:
        async def check_tables(params: FunctionCallParams) -> None:
            receipt = await effect("check-tables", dict(params.arguments))
            await params.result_callback(f"Available {receipt}.")

        llm.register_function(llm_trace.tool_name, check_tables)
        return LLMContext()

    case = Case(
        "pc_provider_trace",
        _build,
        [
            UserSpeech(0.10, 0.12, ""),  # 20 ms sub-threshold burst ignored by VAD
            UserSpeech(
                stt_trace.speech_start,
                stt_trace.speech_end,
                stt_trace.transcript,
                stt_delay=stt_trace.stt_delay,
            ),
        ],
        ScriptedModel()
        .when(tool_succeeded(), say="Two seats are open.", claims=["check-tables"])
        .otherwise(
            say=llm_trace.text,
            call=(llm_trace.tool_name, {"guests": 2}),
            ttft=llm_trace.ttft,
            duration=llm_trace.duration,
        ),
        intents=[Intent("check-tables", tools=(llm_trace.tool_name,))],
        vad_start_secs=vad_trace.min_speech_us / 1_000_000,
        vad_stop_secs=vad_trace.min_silence_us / 1_000_000,
    )
    res = run_case(case)
    assert res.report.valid
    origin = next(e["t_us"] for e in res.events if e["kind"] == "user.origin")
    vad_starts = [e for e in res.events if e["kind"] == "user.vad_start"]
    assert len(vad_starts) == 1
    assert vad_starts[0]["data"]["speech"] == 1  # sub-threshold speech 0 was ignored
    assert vad_starts[0]["t_us"] == origin + to_us(stt_trace.speech_start) + vad_trace.min_speech_us

    finals = [e for e in res.events if e["kind"] == "user.transcript_final"]
    assert len(finals) == 1
    assert finals[0]["t_us"] == origin + stt_trace.expected_final_us
    assert finals[0]["data"]["text"] == stt_trace.transcript

    resps = [e["data"] for e in res.events if e["kind"] == "llm.response"]
    assert len(resps) == 2
    assert resps[0]["text"] == llm_trace.text
    assert resps[0]["tool_calls"][0]["name"] == llm_trace.tool_name
    for r in resps:
        assert_usage_consistent(r["usage"])

    # 2. Streaming TTS trace: 20 ms chunks paced at synthesis_rate starting at ttfb
    tts_trace = STREAMING_TTS_TRACE

    async def _run_tts():
        ledger = Ledger(now_us, run="pc-tts-trace")
        tts = StampedTTS(
            ledger,
            Replies(),
            seconds_per_letter=tts_trace.seconds_per_letter,
            ttfb=tts_trace.ttfb,
            ttfb_us={},
            synthesis_rate=tts_trace.synthesis_rate,
        )
        frames = []
        async for frame in tts.run_tts(tts_trace.text, "ctx-1"):
            if isinstance(frame, TTSAudioRawFrame):
                frames.append((now_us(), len(frame.audio)))
        return frames

    frames = run_virtual(_run_tts)
    assert frames
    assert frames[0][0] == to_us(tts_trace.ttfb)
    assert all(size == tts_trace.chunk_bytes for _, size in frames[:-1])
    step = round(tts_trace.chunk_ms * 1000 / tts_trace.synthesis_rate)
    assert frames[1][0] - frames[0][0] == step


def test_pipecat_realtime_matches_canonical_trace():
    async def _entry(transport: Any, _args: Any) -> None:
        llm = OpenAIRealtimeLLMService(api_key="sk-test")

        async def create_booking(params: FunctionCallParams) -> None:
            receipt = await effect("book-table", dict(params.arguments))
            await params.result_callback(f"Booked {receipt}.")

        llm.register_function("create_booking", create_booking)
        context = LLMContext()
        pair = LLMContextAggregatorPair(context)
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        worker = PipelineWorker(pipeline)
        runner = WorkerRunner(handle_sigint=False)
        await runner.run(worker)

    res = run_case(
        Case(
            name="pc_rt_trace",
            entrypoint=_entry,
            speeches=[
                UserSpeech(0.5, 1.2, "Book a table for two."),
                UserSpeech(3.5, 4.2, "Stop."),
            ],
            policy=ScriptedModel()
            .when(
                tool_succeeded(),
                say=(
                    "Your table for two is booked tonight and we have a full wine list ready "
                    "for your arrival."
                ),
                claims=["book-table"],
            )
            .otherwise(say="One moment.", call=("create_booking", {"guests": 2})),
            intents=[Intent("book-table", tools=("create_booking",))],
            context_policy=ContextPolicy(allow_synthetic_turns=True),
        )
    )
    assert res.report.valid
    kinds = [e["kind"] for e in res.events]
    assert is_subsequence(
        ("user.vad_start", "user.vad_end", "user.transcript_final", "llm.response"),
        kinds,
    )
    assert any(e["kind"] == "tool.returned" for e in res.events)
    assert any(e["kind"] == "realtime.truncated" for e in res.events)
    resps = [e["data"] for e in res.events if e["kind"] == "llm.response"]
    for r in resps:
        assert_usage_consistent(r["usage"])
    assert OPENAI_GA_REALTIME_TRACE.barge_in_client_event == "conversation.item.truncate"
    assert res.report.results["A2"].outcome == "pass"
    assert res.report.results["A3"].outcome == "pass"
