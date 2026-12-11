"""LiveKit ``RealtimeModel`` and ``RealtimeSession`` backed by ``ScriptedRealtimeServer``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Literal

from livekit import rtc
from livekit.agents import llm as lk_llm
from livekit.agents.types import NOT_GIVEN, NotGivenOr

from ..scripted.ceilings import cancel
from ..scripted.clock import now_us
from ..scripted.parties.model import validate_tool_calls, with_offered_tools
from ..scripted.parties.realtime import (
    RealtimeResponse,
    ScriptedRealtimeServer,
    ServerTimelineEvent,
)
from ..scripted.parties.voice import VoicePacer
from ..scripted.timing import WorldOrigin, sleep_until
from . import seams
from .memory import EXTRA, Handles, Memory


class ScriptedRealtimeModel(lk_llm.RealtimeModel):
    """Deterministic in-memory ``lk.llm.RealtimeModel`` backed by ``ScriptedRealtimeServer``."""

    def __init__(
        self,
        server: ScriptedRealtimeServer,
        origin: WorldOrigin,
        memory: Memory,
        handles: Handles,
        *,
        turn_detection: bool = True,
    ) -> None:
        caps = seams.realtime_capabilities(
            message_truncation=True,
            turn_detection=turn_detection,
            user_transcription=True,
            auto_tool_reply_generation=False,
            audio_output=True,
            manual_function_calls=False,
            mutable_chat_context=True,
            mutable_instructions=True,
            mutable_tools=True,
            can_disable_turn_detection=True,
        )
        super().__init__(capabilities=caps)
        self.server = server
        self.origin = origin
        self.memory = memory
        self.handles = handles
        self.active_session: ScriptedRealtimeSession | None = None

    @property
    def model(self) -> str:
        return "earful-scripted-realtime"

    @property
    def provider(self) -> str:
        return "earful"

    def session(self, *, turn_detection_disabled: bool = False) -> ScriptedRealtimeSession:
        disabled = turn_detection_disabled or not self.capabilities.turn_detection
        sess = ScriptedRealtimeSession(self, turn_detection_disabled=disabled)
        self.active_session = sess
        return sess

    async def aclose(self) -> None:
        if self.active_session is not None:
            await self.active_session.aclose()


class ScriptedRealtimeSession(lk_llm.RealtimeSession[Any]):
    """In-memory ``lk.llm.RealtimeSession`` emitting stamped audio frames and server-VAD events."""

    def __init__(
        self, realtime_model: ScriptedRealtimeModel, *, turn_detection_disabled: bool = False
    ) -> None:
        super().__init__(realtime_model)
        self._rt_model = realtime_model
        self._server = realtime_model.server
        self._turn_detection_disabled = turn_detection_disabled
        self._chat_ctx = lk_llm.ChatContext([])
        self._tools = lk_llm.ToolContext([])
        self._tool_list: list[Any] = []
        self._tool_choice: Any = None
        self._instructions = ""
        self._closed = False
        self._timeline_started = False
        self._timeline_task: asyncio.Task[None] | None = None
        self._active_cancel: asyncio.Event | None = None
        self._audio_started = False

    @property
    def chat_ctx(self) -> lk_llm.ChatContext:
        return self._chat_ctx

    @property
    def tools(self) -> lk_llm.ToolContext:
        return self._tools

    async def update_instructions(self, instructions: str) -> None:
        self._instructions = instructions

    def _upsert_remote_item(self, item: Any) -> None:
        iid = seams.item_id(item)
        items = list(self._chat_ctx.items)
        if isinstance(iid, str):
            for idx, existing in enumerate(items):
                if seams.item_id(existing) == iid:
                    items[idx] = item
                    self._chat_ctx = lk_llm.ChatContext(items)
                    return
        items.append(item)
        self._chat_ctx = lk_llm.ChatContext(items)

    async def update_chat_ctx(self, chat_ctx: lk_llm.ChatContext) -> None:
        old_ids = {
            iid for item in self._chat_ctx.items if isinstance((iid := seams.item_id(item)), str)
        }
        new_ids = {iid for item in chat_ctx.items if isinstance((iid := seams.item_id(item)), str)}
        self._chat_ctx = chat_ctx.copy()
        self._server.sync_items(
            self._rt_model.memory.items(list(self._chat_ctx.items)),
            removed_ids=old_ids - new_ids,
        )

    async def update_tools(self, tools: list[Any]) -> None:
        self._tool_list = list(tools)
        self._tools = lk_llm.ToolContext(tools)

    def update_options(self, *, tool_choice: NotGivenOr[Any] = NOT_GIVEN) -> None:
        if tool_choice is not NOT_GIVEN:
            self._tool_choice = seams.normalize_option(tool_choice)

    def push_audio(self, frame: rtc.AudioFrame) -> None:
        if self._closed:
            return
        if not self._audio_started:
            self._audio_started = True
            self._rt_model.origin.mark("microphone", now_us())
            if not self._turn_detection_disabled and not self._timeline_started:
                self._timeline_started = True
                self._timeline_task = asyncio.ensure_future(self._drive_vad())

    def push_video(self, frame: rtc.VideoFrame) -> None:
        _ = frame

    def commit_audio(self) -> None:
        pass

    def clear_audio(self) -> None:
        pass

    def interrupt(self) -> None:
        self._server.note_interrupted()
        if self._active_cancel is not None:
            self._active_cancel.set()

    def truncate(
        self,
        *,
        message_id: str,
        modalities: list[Literal["text", "audio"]],
        audio_end_ms: int,
        audio_transcript: NotGivenOr[str] = NOT_GIVEN,
    ) -> None:
        _ = (modalities, audio_transcript)
        trimmed = self._server.truncate(message_id, audio_end_ms)
        if trimmed is None:
            return
        items = list(self._chat_ctx.items)
        for idx, existing in enumerate(items):
            if seams.item_id(existing) == message_id:
                items[idx] = lk_llm.ChatMessage(
                    id=message_id,
                    role="assistant",
                    content=[trimmed],
                    interrupted=True,
                    extra=dict(seams.item_extra(existing) or {}),
                )
                self._chat_ctx = lk_llm.ChatContext(items)
                break

    def generate_reply(
        self,
        *,
        instructions: NotGivenOr[str] = NOT_GIVEN,
        tool_choice: NotGivenOr[Any] = NOT_GIVEN,
        tools: NotGivenOr[list[Any]] = NOT_GIVEN,
    ) -> asyncio.Future[lk_llm.GenerationCreatedEvent]:
        _ = instructions
        eff_choice = (
            seams.normalize_option(tool_choice)
            if tool_choice is not NOT_GIVEN
            else self._tool_choice
        )
        eff_tools = list(tools) if isinstance(tools, list) else self._tool_list
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[lk_llm.GenerationCreatedEvent] = loop.create_future()
        ev = self._create_generation(
            user_initiated=True, tool_choice=eff_choice, offered_tools=eff_tools
        )
        fut.set_result(ev)
        return fut

    async def aclose(self) -> None:
        self._closed = True
        if self._active_cancel is not None:
            self._active_cancel.set()
        if self._timeline_task is not None:
            cancel(self._timeline_task)
            self._timeline_task = None
        if self._rt_model.active_session is self:
            self._server.schedule.finish()

    async def _drive_vad(self) -> None:
        origin = self._rt_model.origin
        await origin.started.wait()
        assert origin.t0_us is not None

        def _respond() -> None:
            gen_ev = self._create_generation(user_initiated=False)
            self.emit("generation_created", gen_ev)

        async def _on_event(ev: ServerTimelineEvent) -> None:
            if self._closed:
                return
            if ev.kind == "vad_start":
                self._server.on_vad_start(ev.speech)
                self._server.record_vad("start", ev.speech)
                self.emit("input_speech_started", lk_llm.InputSpeechStartedEvent())
            elif ev.kind == "vad_end":
                self._server.record_vad("end", ev.speech)
                self.emit(
                    "input_speech_stopped",
                    lk_llm.InputSpeechStoppedEvent(user_transcription_enabled=True),
                )
                if self._server.on_vad_end(ev.speech):
                    _respond()
            elif ev.kind == "interim":
                self._server.record_user_interim(ev.speech, ev.text)
                self.emit(
                    "input_audio_transcription_completed",
                    seams.input_transcription_completed(
                        item_id=f"rt_user_{ev.speech}", transcript=ev.text, is_final=False
                    ),
                )
            elif ev.kind == "final":
                iid = self._server.record_user_speech(ev.speech, ev.text)
                self._upsert_remote_item(lk_llm.ChatMessage(id=iid, role="user", content=[ev.text]))
                self.emit(
                    "input_audio_transcription_completed",
                    seams.input_transcription_completed(
                        item_id=iid, transcript=ev.text, is_final=True
                    ),
                )
                if self._server.on_final(ev.speech, ev.text):
                    _respond()

        try:
            await self._server.drive_timeline(origin.t0_us, _on_event, stopped=lambda: self._closed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._server.record_error(f"realtime timeline failed: {type(exc).__name__}: {exc}")

    def _create_generation(
        self,
        *,
        user_initiated: bool,
        tool_choice: Any = NOT_GIVEN,
        offered_tools: list[Any] | None = None,
    ) -> lk_llm.GenerationCreatedEvent:
        if self._active_cancel is not None:
            self._active_cancel.set()
        cancel_ev = asyncio.Event()
        self._active_cancel = cancel_ev
        eff_choice = (
            self._tool_choice if tool_choice is NOT_GIVEN else seams.normalize_option(tool_choice)
        )
        eff_tools = self._tool_list if offered_tools is None else offered_tools
        with with_offered_tools(seams.openai_tool_schemas(eff_tools), tool_choice=eff_choice):
            resp = self._server.prepare_response(
                validate_calls=lambda calls: validate_tool_calls(
                    calls,
                    offered=seams.offered_tool_specs(eff_tools),
                    offer_owner="agent",
                    tool_choice=eff_choice,
                )
            )
        if resp.word_chunks:
            self._rt_model.memory.bind_realtime_message(resp.item_id, resp.call, resp.utterance)
        committed_msg = False
        reconnect_task: asyncio.Task[None] | None = None

        def _commit_msg_once() -> None:
            nonlocal committed_msg
            if not committed_msg and resp.word_chunks:
                committed_msg = True
                self._server.commit_assistant_item(resp)
                self._upsert_remote_item(
                    lk_llm.ChatMessage(
                        id=resp.item_id,
                        role="assistant",
                        content=[resp.text],
                        extra={EXTRA: resp.call},
                    )
                )

        async def _await_reconnect() -> None:
            nonlocal reconnect_task
            if reconnect_task is None:
                if not self._server.has_pending_reconnect():
                    return
                reconnect_task = asyncio.ensure_future(self._server.maybe_reconnect())
            await reconnect_task

        async def _message_stream() -> AsyncIterator[lk_llm.MessageGeneration]:
            if not resp.word_chunks:
                return
            modalities_fut: asyncio.Future[list[Literal["text", "audio"]]] = (
                asyncio.get_running_loop().create_future()
            )
            modalities_fut.set_result(["audio", "text"])
            yield lk_llm.MessageGeneration(
                message_id=resp.item_id,
                text_stream=self._text_stream(resp, cancel_ev, _commit_msg_once, _await_reconnect),
                audio_stream=self._audio_stream(
                    resp, cancel_ev, _commit_msg_once, _await_reconnect
                ),
                modalities=modalities_fut,
            )

        async def _function_stream() -> AsyncIterator[lk_llm.FunctionCall]:
            if not resp.tool_calls:
                if not resp.word_chunks and resp.stall_us is not None:
                    with self._server.activity.working():
                        await _await_reconnect()
                        self._server.record_fault("llm.stall", resp.call, resp.stall_us)
                        await sleep_until(now_us(), resp.stall_us)
                return
            with self._server.activity.working():
                await _await_reconnect()
                t0 = now_us()
                if resp.ttft_us > 0:
                    await sleep_until(t0, resp.ttft_us)
                await self._server.await_tool_calls_due(t0, resp, stalled=False)
                for tc in resp.tool_calls:
                    if cancel_ev.is_set() or self._closed:
                        return
                    fc_id = self._server.commit_function_call(tc)
                    fc = lk_llm.FunctionCall(
                        id=fc_id,
                        call_id=tc.call_id or "",
                        name=tc.name,
                        arguments=tc.arguments,
                        extra={EXTRA: resp.call},
                    )
                    self._upsert_remote_item(fc)
                    yield fc

        return lk_llm.GenerationCreatedEvent(
            message_stream=_message_stream(),
            function_stream=_function_stream(),
            user_initiated=user_initiated,
            response_id=resp.response_id,
        )

    async def _text_stream(
        self,
        resp: RealtimeResponse,
        cancel_ev: asyncio.Event,
        commit_msg: Any,
        await_reconnect: Any,
    ) -> AsyncIterator[str]:
        await await_reconnect()
        t0 = now_us()
        if resp.ttft_us > 0:
            await sleep_until(t0, resp.ttft_us)
        if resp.drop_words and resp.utterance is not None:
            self._server.record_fault(
                "tts.drop_word_events", resp.utterance, resp.drop_word_cutoff_us
            )
        prev_end_ms = 0
        for idx, (word, _pcm, end_ms) in enumerate(resp.word_chunks):
            word_start_us = prev_end_ms * 1000
            prev_end_ms = end_ms
            if cancel_ev.is_set() or self._closed:
                return
            keep = not resp.drop_words or (
                resp.drop_word_cutoff_us is not None and word_start_us < resp.drop_word_cutoff_us
            )
            if keep:
                yield word if idx == 0 else f" {word}"
            if idx == 0 and resp.stall_us is not None:
                self._server.record_fault("llm.stall", resp.call, resp.stall_us)
                await sleep_until(now_us(), resp.stall_us)

    async def _audio_stream(
        self,
        resp: RealtimeResponse,
        cancel_ev: asyncio.Event,
        commit_msg: Any,
        await_reconnect: Any,
    ) -> AsyncIterator[rtc.AudioFrame]:
        rate = self._server.sample_rate

        def _on_pacing_fault(of: str, us: int | None) -> None:
            if resp.utterance is not None:
                self._server.record_fault(of, resp.utterance, us)

        with self._server.activity.working():
            await await_reconnect()
            t0 = now_us()
            pacer = VoicePacer(
                t0_us=t0,
                ttfb_us=max(resp.ttfb_us, resp.ttft_us),
                sample_rate=rate,
                rate=self._server.tts_synthesis_rate,
                burst=resp.tts_burst,
                stall_us=resp.tts_stall_us,
            )
            for idx, (_word, pcm, _end_ms) in enumerate(resp.word_chunks):
                async for piece in pacer.chunks(pcm, _on_pacing_fault):
                    if cancel_ev.is_set() or self._closed:
                        return
                    commit_msg()
                    yield rtc.AudioFrame(
                        data=piece,
                        sample_rate=rate,
                        num_channels=1,
                        samples_per_channel=len(piece) // 2,
                    )
                if idx == 0 and resp.stall_us is not None:
                    self._server.record_fault("llm.stall", resp.call, resp.stall_us)
                    await sleep_until(now_us(), resp.stall_us)
            if not resp.incomplete and resp.duration_us > 0:
                await sleep_until(t0, resp.duration_us + (resp.stall_us or 0))


__all__ = ["ScriptedRealtimeModel", "ScriptedRealtimeSession"]
