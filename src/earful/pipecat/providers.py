"""Scripted model responses and stamped audio for Pipecat."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    Frame,
    FunctionCallFromLLM,
    FunctionCallResultFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings, TTSSettings
from pipecat.services.tts_service import TTSService

from ..core.ledger import Ledger
from ..core.timebase import to_seconds, to_us
from ..scripted.clock import now_us
from ..scripted.model import Policy, Replies, ToolCall, misfit
from ..scripted.parties.activity import Activity
from ..scripted.parties.model import claim_spans, fragments, identified_calls, reply_for
from ..scripted.parties.voice import Synthesis
from ..scripted.voice import SHORTEST, StampTable
from ..scripted.world import sleep_until
from . import seams
from .memory import CALL, IN_PROGRESS, Memory, summarize
from .tools import ToolWitness
from .user import ScriptedSTT, ScriptedUser

SAMPLE_RATE = 24000


class ScriptedLLM(LLMService):
    """The scripted model, as a Pipecat service. Records every context it is shown."""

    def __init__(
        self,
        ledger: Ledger,
        policy: Policy,
        errors: list[str],
        witness: ToolWitness,
        *,
        ttft_us: dict[int, int],
        duration_us: dict[int, int],
        allow_dynamic_tools: bool = False,
    ) -> None:
        self.error_results: dict[str, str] = {}
        self.memory: Memory | None = None
        super().__init__(
            settings=LLMSettings(
                model=None,
                system_instruction=None,
                temperature=None,
                max_tokens=None,
                top_p=None,
                top_k=None,
                frequency_penalty=None,
                presence_penalty=None,
                seed=None,
                filter_incomplete_user_turns=False,
                user_turn_completion_config=None,
                use_provider_thinking_default=False,
            )
        )
        self._ledger, self._policy, self._errors, self._witness = ledger, policy, errors, witness
        self._ttft_us, self._duration_us = ttft_us, duration_us
        self._allow_dynamic_tools = allow_dynamic_tools
        self._call_ids: set[str] = set()
        self._calls = 0
        self._explicit: dict[str, Any] = {}
        self._witnessed: list[object] = []  # handlers the witness is already around
        self.listed: frozenset[str] | None = None  # the functions the header names, once written
        self.activity = Activity()
        self.replies = Replies()

    def register_function(
        self,
        function_name: str | None,
        handler: Any,
        *,
        cancel_on_interruption: bool | None = None,
        timeout_secs: float | None = None,
        cancellable_by_llm: bool | None = None,
    ) -> None:
        super().register_function(
            function_name,
            handler,
            cancel_on_interruption=cancel_on_interruption,
            timeout_secs=timeout_secs,
            cancellable_by_llm=cancellable_by_llm,
        )
        if self._allow_dynamic_tools:
            self.witness_tools()

    def register_direct_function(
        self,
        handler: Any,
        *,
        cancel_on_interruption: bool | None = None,
        timeout_secs: float | None = None,
    ) -> None:
        super().register_direct_function(
            handler,
            cancel_on_interruption=cancel_on_interruption,
            timeout_secs=timeout_secs,
        )
        if self._allow_dynamic_tools:
            self.witness_tools()

    def unregister_function(self, function_name: str | None) -> None:
        super().unregister_function(function_name)
        if self._allow_dynamic_tools:
            self.witness_tools()

    def witness_tools(self, advertised: Any = None) -> None:
        """Put the witness around every function the application has registered, however
        it did so. ``advertised`` is a context's tools, whose handlers Pipecat registers
        when it first sees the context."""
        functions, cancel = seams.registered(self), seams.cancel_tools(self)
        if advertised is not None:
            self._explicit = {name: item.handler for name, item in functions.items() if name}
            seams.sync_handlers(self, advertised)
        for name, item in functions.items():
            if name in cancel or item.handler in self._witnessed:
                continue  # Pipecat's own tool, or one already wrapped
            if isinstance(item.handler, DirectFunctionWrapper):
                item.handler.function = self._witness.wrap(item.handler.function, direct=True)
                self._witnessed.append(item.handler)
            else:
                item.handler = self._witness.wrap(item.handler)
                self._witnessed.append(item.handler)
        names = {name or "*" for name in functions if name not in cancel}
        if self.listed is not None and not self._allow_dynamic_tools:
            new = sorted(names - self.listed)
            if new:
                self._witness.refusal = (
                    f"the bot registered {new[0]!r} after bot() returned, so the run's header "
                    "does not list it; dynamically registered handlers cannot be tested"
                )
        self._witness.names = names

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, LLMContextFrame):
            for tool in seams.schema_handlers(frame.context.tools):
                handler = tool.handler
                if (
                    handler is not None
                    and tool.name in self._explicit
                    and handler != self._explicit[tool.name]
                ):
                    self._witness.refusal = (
                        f"bot() registered {tool.name!r} ahead of a different handler advertised "
                        "by the pipeline; Pipecat would call the bot's handler in its place"
                    )
                    return
        await super().process_frame(frame, direction)
        if not isinstance(frame, LLMContextFrame):
            await self.push_frame(frame, direction)
            return
        self.witness_tools()  # the base class has just registered what this context advertises
        foreign = [name for name in seams.extensions(self) if name != "AsyncToolLLMExtension"]
        if foreign and self._witness.refusal is None:
            self._witness.refusal = (
                f"the bot attaches the LLM extension {foreign[0]}, which can change what the "
                "model's replies say on their way out; Earful scripts the model"
            )
        if self._witness.refusal:
            return
        self._calls += 1
        call = self._calls
        start = LLMFullResponseStartFrame()
        start.metadata[CALL] = call
        await self.push_frame(start)
        try:
            with self.activity.working():
                await self._generate(frame.context, call)
        finally:
            await self.push_frame(LLMFullResponseEndFrame())

    async def push_frame(
        self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM
    ) -> None:
        if (
            isinstance(frame, FunctionCallResultFrame)
            and direction is FrameDirection.DOWNSTREAM
            and (frame.error or not self.has_function(frame.function_name))
        ):
            self.error_results[frame.tool_call_id] = json.dumps(frame.result, ensure_ascii=False)
        await super().push_frame(frame, direction)

    def _unfit(self, tool: ToolCall, context: LLMContext) -> str | None:
        """What is wrong with a scripted call that no registered function can take, or None."""
        if not self.has_function(tool.name):
            return (
                f"the scripted model called {tool.name!r}, which the bot has not registered; "
                f"it has {sorted(self._witness.names)}"
            )
        # A function the context does not advertise declares no parameters to check against.
        advertised = context.tools.standard_tools if isinstance(context.tools, ToolsSchema) else []
        declared = next((schema for schema in advertised if schema.name == tool.name), None)
        return None if declared is None else misfit(tool, declared.properties, declared.required)

    async def run_inference(
        self,
        context: LLMContext,
        max_tokens: int | None = None,
        system_instruction: str | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str | None:
        self._calls += 1
        call = self._calls
        messages = list(context.get_messages())
        if system_instruction:
            messages = [{"role": "system", "content": system_instruction}, *messages]
        items = summarize(messages, self.error_results, None)
        self._ledger.append(
            "llm",
            "llm.request",
            call=call,
            handle=None,
            step=None,
            agent=None,
            items=items,
            side=True,
        )
        reply = reply_for(self._policy, items, self._errors, call)
        claims = claim_spans(reply, call)
        chunks: list[str] = []
        with self.activity.working():
            async for text in fragments(
                self._ledger,
                call,
                reply,
                [],
                claims,
                self._ttft_us,
                self._duration_us,
                self.replies,
            ):
                chunks.append(text)
        return "".join(chunks)

    async def _generate(self, context: LLMContext, call: int) -> None:
        is_side = self.memory is not None and not self.memory.is_primary_context(context)
        items = summarize(
            context.get_messages(), self.error_results, None if is_side else self.memory
        )
        extra: dict[str, Any] = {"side": True} if is_side else {}
        self._ledger.append(
            "llm",
            "llm.request",
            call=call,
            handle=None,
            step=None,
            agent=None,
            items=items,
            **extra,
        )
        reply = reply_for(self._policy, items, self._errors, call)
        tool_calls = []
        for tool in identified_calls(call, reply.tool_calls, self._call_ids, self._errors):
            tool_calls.append(tool)
            wrong = self._unfit(tool, context)
            if wrong is not None:
                self._errors.append(f"call {call}: {wrong}")
        claims = claim_spans(reply, call)
        async for text in fragments(
            self._ledger,
            call,
            reply,
            tool_calls,
            claims,
            self._ttft_us,
            self._duration_us,
            self.replies,
        ):
            await self.push_frame(LLMTextFrame(text))
        if tool_calls:
            await self.run_function_calls(
                [
                    FunctionCallFromLLM(
                        function_name=t.name,
                        tool_call_id=t.call_id or "",
                        arguments=json.loads(t.arguments),
                        context=context,
                    )
                    for t in tool_calls
                ]
            )


class StampedTTS(TTSService):
    """The LiveKit adapter's stamped voice, as a Pipecat service: the sink reads from the
    audio the stamp of the word each sample belongs to."""

    def __init__(
        self,
        ledger: Ledger,
        replies: Replies,
        *,
        seconds_per_letter: float,
        ttfb: float,
        ttfb_us: dict[int, int],
        word_timestamps: bool = False,
        drop_word_events: dict[int, int | None] | None = None,
        reconnect_delay: dict[int, int] | None = None,
    ) -> None:
        # A voice that says when each word starts lets Pipecat keep, of an interrupted
        # reply, the words whose time had come. One that does not gives it a sentence's
        # text only once the whole sentence has been written out.
        self._word_timestamps = word_timestamps
        super().__init__(
            push_text_frames=not word_timestamps,
            push_start_frame=True,
            push_stop_frames=True,
            sample_rate=SAMPLE_RATE,
            settings=TTSSettings(model=None, voice=None, language=None),
        )
        self._ledger, self._replies = ledger, replies
        self._letter_us, self._ttfb_us, self._ttfb_by_utterance = (
            to_us(seconds_per_letter),
            to_us(ttfb),
            ttfb_us,
        )
        if (SAMPLE_RATE * self._letter_us + 500_000) // 1_000_000 < SHORTEST:
            raise ValueError(f"seconds_per_letter is shorter than {SHORTEST} audio samples")
        self._drop_word_events = dict(drop_word_events or {})
        self._dropped_logged: set[int] = set()
        self._reconnect_delay = dict(reconnect_delay or {})
        self._reconnects = 0
        self._utterances = 0
        self._reply: str | None = None  # the model reply being generated, if one is
        self._open: dict[str, _Utterance] = {}  # by reply, or by audio context outside one
        self._processing: Frame | None = None
        self._bound: dict[str, int] = {}  # context id -> the model call it speaks
        self._own: dict[str, int] = {}  # context id -> the application's utterance it speaks
        self.activity = Activity()
        self.table = StampTable(sample_rate=SAMPLE_RATE)

    async def on_turn_context_created(self, context_id: str) -> None:
        frame = self._processing
        call = frame.metadata.get(CALL) if isinstance(frame, LLMFullResponseStartFrame) else None
        if isinstance(call, int):
            self._bound[context_id] = call
        await super().on_turn_context_created(context_id)

    def spoken_for(self, context_id: str | None) -> tuple[int | None, int | None]:
        """The model call, or the direct utterance, a voice context speaks."""
        if context_id is None:
            return None, None
        return self._bound.get(context_id), self._own.get(context_id)

    async def run_tts(self, text: str, context_id: str) -> AsyncGenerator[Frame | None, None]:
        # Pipecat hands over one sentence at a time. A reply's sentences are one utterance,
        # as a reply's stream is one in the LiveKit adapter, even where Pipecat ends an
        # audio context between two of them because the model was slow.
        call = self._bound.get(context_id)
        key = f"call {call}" if call is not None else context_id
        one = self._open.get(key)
        first = one is None  # the utterance waits for its first audio once
        if one is None:
            self._utterances += 1
            if call is None:
                self._own[context_id] = self._utterances
            one = self._open[key] = _Utterance(
                number=self._utterances,
                ledger=self._ledger,
                table=self.table,
                sample_rate=SAMPLE_RATE,
                letter_us=self._letter_us,
                ttfb_us=self._ttfb_by_utterance.get(self._utterances, self._ttfb_us),
                call=call,
                part=self._replies.next_part(call),
                handle=None,
            )
        one.contexts.add(context_id)
        t0, starts, pcm = now_us(), [], bytearray()
        for word in text.split():
            starts.append((word, one.spoken[context_id] / SAMPLE_RATE))
            pcm.extend(one.render(word))
            one.spoken[context_id] += one.word_samples[-1]
        with self.activity.working():
            if first:
                await sleep_until(t0, one.ttfb_us)
            if pcm and one.number in self._drop_word_events:
                cutoff_us = self._drop_word_events[one.number]
                if one.number not in self._dropped_logged:
                    self._dropped_logged.add(one.number)
                    self._ledger.append(
                        "world",
                        "provider.fault_injected",
                        of="tts.drop_word_events",
                        nth=one.number,
                        us=cutoff_us,
                    )
                if self._word_timestamps:
                    kept = [
                        (w, t) for w, t in starts if cutoff_us is not None and to_us(t) < cutoff_us
                    ]
                    if kept:
                        await self.add_word_timestamps(kept, context_id)
            elif pcm and self._word_timestamps:
                await self.add_word_timestamps(starts, context_id)
            if pcm:
                yield TTSAudioRawFrame(bytes(pcm), SAMPLE_RATE, 1, context_id=context_id)

    async def push_frame(
        self, frame: Frame, direction: FrameDirection = FrameDirection.DOWNSTREAM
    ) -> None:
        if isinstance(frame, TTSStoppedFrame) and frame.context_id is not None:
            for key, one in list(self._open.items()):
                one.contexts.discard(frame.context_id)
                if not one.contexts and key != self._reply:
                    self.close(key)  # the reply's last sentence has been synthesized
        await super().push_frame(frame, direction)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, InterruptionFrame):
            had_speech = bool(self._open or self._utterances > 0)
            self.close_all()  # nothing more of these replies will be synthesized
            self._reply = None
            if had_speech:
                self._reconnects += 1
                delay_us = self._reconnect_delay.get(self._reconnects)
                if delay_us is not None:
                    self._ledger.append(
                        "world",
                        "provider.fault_injected",
                        of="tts.reconnect_delay",
                        nth=self._reconnects,
                        us=delay_us,
                    )
                    with self.activity.working():
                        await asyncio.sleep(to_seconds(delay_us))
        elif isinstance(frame, LLMFullResponseStartFrame):
            call = frame.metadata.get(CALL)
            self._reply = f"call {call}" if isinstance(call, int) else None
        self._processing = frame
        try:
            await super().process_frame(frame, direction)
        finally:
            self._processing = None
        if isinstance(frame, LLMFullResponseEndFrame) and self._reply is not None:
            reply, self._reply = self._reply, None
            if reply in self._open and not self._open[reply].contexts:
                self.close(reply)  # its audio contexts had all ended before the reply did

    def close_all(self) -> None:
        for key in list(self._open):
            self.close(key)

    def close(self, key: str) -> None:
        one = self._open.pop(key, None)
        if one is None:
            return
        one.finish()


@dataclass
class _Utterance(Synthesis):
    contexts: set[str] = field(default_factory=set)  # audio contexts still open
    spoken: Counter[str] = field(default_factory=Counter)  # samples so far, by context


__all__ = [
    "IN_PROGRESS",
    "SAMPLE_RATE",
    "ScriptedLLM",
    "ScriptedSTT",
    "ScriptedUser",
    "StampedTTS",
    "summarize",
]
