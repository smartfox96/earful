"""Pipecat adapter equivalence tests against committed real-provider wire traces."""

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
    OPENAI_CHAT_COMPLETIONS_SSE_TRACE,
    SILERO_VAD_CONFIG,
    SILERO_VAD_WIRE_TRACE,
    STREAMING_STT_CONFIG,
    STREAMING_STT_WIRE_TRACE,
    STREAMING_TTS_CONFIG,
    STREAMING_TTS_WIRE_TRACE,
    assert_usage_consistent,
    is_subsequence,
    normalize_chat_completions_trace,
    normalize_stt_trace,
    normalize_tts_trace,
    normalize_vad_trace,
)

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
from earful.pipecat.realtime import PipecatRealtimeBridge
from earful.pipecat.voice import StampedTTS
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.model import Replies


def test_pipecat_vad_stt_llm_tts_match_canonical_traces():
    # 1. Silero VAD + Streaming STT + Chat Completions SSE trace end-to-end
    exp_vad_start, _, _ = normalize_vad_trace(SILERO_VAD_WIRE_TRACE)
    _, exp_final_us, exp_final_text = normalize_stt_trace(STREAMING_STT_WIRE_TRACE)
    exp_text, exp_calls, _ = normalize_chat_completions_trace(OPENAI_CHAT_COMPLETIONS_SSE_TRACE)
    tool_name = exp_calls[0]["name"]

    def _build(llm: Any) -> LLMContext:
        async def check_tables(params: FunctionCallParams) -> None:
            receipt = await effect("check-tables", dict(params.arguments))
            await params.result_callback(f"Available {receipt}.")

        llm.register_function(tool_name, check_tables)
        return LLMContext()

    case = Case(
        "pc_provider_trace",
        _build,
        [
            UserSpeech(0.10, 0.12, ""),  # 20 ms sub-threshold burst ignored by VAD
            UserSpeech(
                STREAMING_STT_CONFIG["speech_start"],
                STREAMING_STT_CONFIG["speech_end"],
                STREAMING_STT_CONFIG["transcript"],
                stt_delay=STREAMING_STT_CONFIG["stt_delay"],
            ),
        ],
        ScriptedModel()
        .when(tool_succeeded(), say="Two seats are open.", claims=["check-tables"])
        .otherwise(say=exp_text, call=(tool_name, {"guests": 2}), ttft=0.1, duration=0.4),
        intents=[Intent("check-tables", tools=(tool_name,))],
        vad_start_secs=SILERO_VAD_CONFIG["min_speech_us"] / 1_000_000,
        vad_stop_secs=SILERO_VAD_CONFIG["min_silence_us"] / 1_000_000,
    )
    res = run_case(case)
    assert res.report.valid
    origin = next(e["t_us"] for e in res.events if e["kind"] == "user.origin")
    vad_starts = [e for e in res.events if e["kind"] == "user.vad_start"]
    assert len(vad_starts) == 1
    assert vad_starts[0]["data"]["speech"] == 1  # sub-threshold speech 0 was ignored
    assert vad_starts[0]["t_us"] == origin + exp_vad_start

    finals = [e for e in res.events if e["kind"] == "user.transcript_final"]
    assert len(finals) == 1
    assert finals[0]["t_us"] == origin + exp_final_us
    assert finals[0]["data"]["text"] == exp_final_text

    resps = [e["data"] for e in res.events if e["kind"] == "llm.response"]
    assert len(resps) == 2
    assert resps[0]["text"] == exp_text
    assert resps[0]["tool_calls"][0]["name"] == tool_name
    for r in resps:
        assert_usage_consistent(r["usage"])

    # 2. Streaming TTS trace: 20 ms chunks with 40 ms prebuffer then 10 ms pacing at 2.0x
    exp_times, exp_sizes, _ = normalize_tts_trace(STREAMING_TTS_WIRE_TRACE)

    async def _run_tts():
        ledger = Ledger(now_us, run="pc-tts-trace")
        tts = StampedTTS(
            ledger,
            Replies(),
            seconds_per_letter=STREAMING_TTS_CONFIG["seconds_per_letter"],
            ttfb=STREAMING_TTS_CONFIG["ttfb"],
            ttfb_us={},
            synthesis_rate=STREAMING_TTS_CONFIG["synthesis_rate"],
        )
        frames = []
        async for frame in tts.run_tts(STREAMING_TTS_CONFIG["text"], "ctx-1"):
            if isinstance(frame, TTSAudioRawFrame):
                frames.append((now_us(), len(frame.audio)))
        return frames

    frames = run_virtual(_run_tts)
    assert len(frames) >= len(exp_times)
    assert [t for t, _ in frames[: len(exp_times)]] == exp_times
    assert [size for _, size in frames[: len(exp_sizes)]] == exp_sizes
    assert frames[0][0] == to_us(STREAMING_TTS_CONFIG["ttfb"])


def test_pipecat_realtime_matches_canonical_trace(monkeypatch):
    bridges: list[PipecatRealtimeBridge] = []
    orig_install = PipecatRealtimeBridge.install

    def _capture_install(self: PipecatRealtimeBridge, registrations: Any) -> None:
        bridges.append(self)
        orig_install(self, registrations)

    monkeypatch.setattr(PipecatRealtimeBridge, "install", _capture_install)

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
        )
    )
    assert res.report.valid
    kinds = [e["kind"] for e in res.events]
    assert is_subsequence(
        ("user.vad_start", "user.vad_end", "user.transcript_final", "llm.response"),
        kinds,
    )
    assert any(e["kind"] == "user.transcript_interim" for e in res.events)
    assert any(e["kind"] == "tool.returned" for e in res.events)
    assert any(e["kind"] == "realtime.truncated" for e in res.events)
    resps = [e["data"] for e in res.events if e["kind"] == "llm.response"]
    for r in resps:
        assert_usage_consistent(r["usage"])

    # Assert actual client WebSocket JSON frames emitted by OpenAIRealtimeLLMService
    assert len(bridges) == 1
    sent = bridges[0].sent_messages
    assert any(m.get("type") == "session.update" for m in sent)
    assert any(
        m.get("type") == "conversation.item.create"
        and (m.get("item") or {}).get("type") == "function_call_output"
        for m in sent
    )
    assert any(m.get("type") == "response.create" for m in sent)
    truncates = [m for m in sent if m.get("type") == "conversation.item.truncate"]
    assert truncates and any(int(m.get("audio_end_ms", 0)) > 0 for m in truncates)
    # Server transcription deltas are incremental suffixes whose concatenation has no duplication.
    deltas_by_item: dict[str, list[str]] = {}
    for msg in bridges[0].received_messages:
        if msg.get("type") == "conversation.item.input_audio_transcription.delta":
            deltas_by_item.setdefault(str(msg.get("item_id")), []).append(str(msg.get("delta", "")))
    multi = [parts for parts in deltas_by_item.values() if len(parts) >= 2]
    assert multi
    joined = "".join(multi[0])
    assert "Book a table for two.".startswith(joined) and "BookBook" not in joined
    assert res.report.results["A2"].outcome == "pass"
    assert res.report.results["A3"].outcome == "pass"
    assert res.report.results["M2"].outcome == "pass"
