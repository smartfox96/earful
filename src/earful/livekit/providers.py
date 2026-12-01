"""Scripted LLM and TTS for a real AgentSession.
Authors give times in seconds; the providers compute in integer microseconds."""

from __future__ import annotations

import asyncio
from typing import Any, NoReturn

from livekit.agents import llm as lk_llm
from livekit.agents import tts as lk_tts
from livekit.agents import utils

from ..core.ledger import Ledger
from ..core.timebase import to_seconds, to_us
from ..scripted.model import Claim, Policy, Replies, Reply, ToolCall, misfit
from ..scripted.parties.activity import Activity
from ..scripted.parties.model import claim_spans, fragments, identified_calls, reply_for
from ..scripted.parties.voice import Synthesis as _Synthesis
from ..scripted.provider_errors import (
    record_errors_in,
    scripted,
    scripted_call,
    stop_recording_errors,
)
from ..scripted.voice import SHORTEST, StampTable, letters
from ..scripted.world import UserSpeech, WorldOrigin, vad_segments
from ..scripted.world import sleep_until as _sleep_until
from . import seams
from .memory import EXTRA, Handles, Memory, node_agent, serving, voice_agent
from .seams import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions, summarize_item
from .tools import unwitnessed


def starting_history(items: list[Any]) -> list[dict[str, Any]]:
    """The items an agent's context holds before the run, for the header. Their identifiers
    are random and the header is not normalized, so each is null."""
    return [{**summarize_item(item), "id": None} for item in items]


class ScriptedLLM(lk_llm.LLM[NoReturn]):
    """Deterministic model. Also the memory witness: it records every context it is shown."""

    def __init__(
        self,
        ledger: Ledger,
        policy: Policy,
        errors: list[str],
        *,
        ttft_us: dict[int, int] | None = None,
        duration_us: dict[int, int] | None = None,
        handles: Handles | None = None,
        delivered: list[tuple[int, str]] | None = None,
    ) -> None:
        super().__init__()
        self._ledger = ledger
        self._policy = policy
        self._errors = errors
        # Model call (from 1) -> a delay the scenario declared, in place of the reply's own.
        self._ttft_us, self._duration_us = dict(ttft_us or {}), dict(duration_us or {})
        self._calls = 0
        self._call_ids: set[str] = set()
        self.activity = Activity()
        self.replies = Replies()
        self.handles = handles or Handles()
        self.memory = Memory(self.replies, self.handles, delivered if delivered is not None else [])
        self.refusal: str | None = None

    def chat(
        self,
        *,
        chat_ctx: lk_llm.ChatContext,
        tools: Any = None,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
        parallel_tool_calls: Any = None,
        tool_choice: Any = None,
        **kwargs: Any,
    ) -> lk_llm.LLMStream:
        served = serving(self.handles, voice=False)
        stream = _ScriptedLLMStream(
            self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options
        )
        stream.asked = (tool_choice, parallel_tool_calls)
        stream.served = served
        stream.agent = node_agent() if served is not None else None
        return stream


def _unfit(tools: list[Any], calls: tuple[ToolCall, ...]) -> list[str]:
    """What is wrong with each scripted call that the tools offered for it cannot take."""
    kinds = (lk_llm.FunctionTool, lk_llm.RawFunctionTool)
    offered = {tool.info.name: tool for tool in tools if isinstance(tool, kinds)}
    out: list[str | None] = []
    for call in calls:
        tool = offered.get(call.name)
        if tool is None:
            out.append(
                f"the scripted model called {call.name!r}, which the agent does not offer; "
                f"it offers {sorted(offered)}"
            )
        elif isinstance(tool, lk_llm.FunctionTool):  # a raw tool's schema is its author's own
            schema = lk_llm.utils.build_legacy_openai_schema(tool, internally_tagged=True)
            taken = schema["parameters"]
            out.append(misfit(call, taken.get("properties", {}), taken.get("required", ())))
    return [wrong for wrong in out if wrong is not None]


def _unserved(tool_choice: Any, parallel: Any, calls: tuple[ToolCall, ...]) -> str | None:
    """How the scripted reply breaks what the request allowed, which a real model keeps to."""
    names = [call.name for call in calls]
    if tool_choice == "none" and names:
        return (
            f"the request allowed no tool call (tool_choice='none'), and the scripted model "
            f"called {names}. livekit-agents asks so once max_tool_steps rounds of tool calls "
            "have run, and while the session closes: script a reply without a call for that "
            "request"
        )
    if tool_choice == "required" and not names:
        return (
            "the request required a tool call (tool_choice='required'), and the scripted "
            "model made none"
        )
    if isinstance(tool_choice, dict):
        wanted = tool_choice.get("function", {}).get("name")
        if not names or any(name != wanted for name in names):
            return (
                f"the request asked for a call of {wanted!r}, and the scripted model called {names}"
            )
    if parallel is False and len(names) > 1:
        return f"the request allowed one tool call at a time, and the scripted model called {names}"
    return None


class _ScriptedLLMStream(lk_llm.LLMStream):
    asked: tuple[Any, Any] = (None, None)  # tool_choice and parallel_tool_calls
    served: tuple[int, int] | None = None  # the speech handle and step of the reply it serves
    agent: str | None = None  # the agent whose llm_node made the call

    @scripted("model")
    async def _run(self) -> None:
        model = seams.model_of(self)
        assert isinstance(model, ScriptedLLM)
        model._calls += 1
        call = model._calls

        items = model.memory.items(list(self.chat_ctx.items))
        handle, step = self.served or (None, None)
        is_side = self.served is None
        requested_seq = (
            model.handles.created_seq.get(handle) if handle is not None and step == 1 else None
        )
        optional: dict[str, Any] = {}
        if is_side:
            optional["side"] = True
        if requested_seq is not None:
            optional["requested_seq"] = requested_seq
        model._ledger.append(
            "llm",
            "llm.request",
            call=call,
            handle=handle,
            step=step,
            agent=self.agent,
            items=items,
            **optional,
        )
        if self.served is not None:
            if self.served in model.replies.serving:
                model.refusal = (
                    "the agent's llm_node called the model twice for one reply, so which call "
                    "was voiced cannot be known"
                )
            else:
                model.replies.serving[self.served] = call
        missed = unwitnessed(list(self.tools))
        if missed:
            model._errors.append(f"call {call}: the model is offered {missed} without the witness")
        reply = reply_for(model._policy, items, model._errors, call)
        model._errors += [f"call {call}: {wrong}" for wrong in _unfit(self.tools, reply.tool_calls)]
        unserved = _unserved(*self.asked, reply.tool_calls)
        if unserved is not None:
            model._errors.append(f"call {call}: {unserved}")
        claims = claim_spans(reply, call, model._errors)
        tool_calls = list(identified_calls(call, reply.tool_calls, model._call_ids, model._errors))
        with model.activity.working():
            async for text in fragments(
                model._ledger,
                call,
                reply,
                tool_calls,
                claims,
                model._ttft_us,
                model._duration_us,
                model.replies,
            ):
                self._chunk(call, content=text, is_side=is_side)
        extra = {} if is_side else {EXTRA: call}
        if tool_calls:
            self._chunk(
                call,
                tool_calls=[
                    lk_llm.FunctionToolCall(
                        name=t.name, arguments=t.arguments, call_id=t.call_id or "", extra=extra
                    )
                    for t in tool_calls
                ],
                is_side=is_side,
            )

    def _chunk(
        self,
        call: int,
        *,
        content: str | None = None,
        tool_calls: Any = None,
        is_side: bool = False,
    ) -> None:
        # The framework copies a chunk's extra data onto the message it stores for the reply.
        delta = lk_llm.ChoiceDelta(
            role="assistant",
            content=content,
            tool_calls=tool_calls or [],
            extra={} if is_side else {EXTRA: call},
        )
        seams.send_event(self, lk_llm.ChatChunk(id=f"scripted-llm-{call}", delta=delta))


class StampedTTS(lk_tts.TTS[NoReturn]):
    """Emits PCM from which the sink reads the stamp of the word each sample belongs to.
    A word's audio lasts ``seconds_per_letter`` for each of its letters."""

    def __init__(
        self,
        ledger: Ledger,
        replies: Replies,
        *,
        handles: Handles | None = None,
        sample_rate: int = 24000,
        seconds_per_letter: float = 0.06,
        ttfb: float = 0.2,
        ttfb_us: dict[int, int] | None = None,
        drop_word_events: dict[int, int | None] | None = None,
        reconnect_delay: dict[int, int] | None = None,
    ) -> None:
        super().__init__(
            capabilities=lk_tts.TTSCapabilities(streaming=True),
            sample_rate=sample_rate,
            num_channels=1,
        )
        self._ledger = ledger
        self._replies = replies
        self._handles = handles or Handles()
        self._ttfb_us = to_us(ttfb)
        # Utterance (from 1) -> a time to first audio the scenario declared for it.
        self._ttfb_by_utterance = dict(ttfb_us or {})
        self._drop_word_events = dict(drop_word_events or {})
        self._reconnect_delay = dict(reconnect_delay or {})
        self._needs_reconnect = False
        self._last_utterance_seq = -1
        self._reconnects = 0
        self._letter_us = to_us(seconds_per_letter)
        if (sample_rate * self._letter_us + 500_000) // 1_000_000 < SHORTEST:
            raise ValueError(f"seconds_per_letter is shorter than {SHORTEST} audio samples")
        self._utterances = 0
        self.activity = Activity()
        self.table = StampTable(sample_rate=sample_rate)

    async def maybe_reconnect(self) -> None:
        cleared = self._last_utterance_seq >= 0 and any(
            e["kind"] == "sink.clear" and e["seq"] > self._last_utterance_seq
            for e in self._ledger.events
        )
        if not (self._needs_reconnect or cleared):
            return
        self._needs_reconnect = False
        self._last_utterance_seq = len(self._ledger.events)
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
            await asyncio.sleep(to_seconds(delay_us))

    def note_interrupted(self) -> None:
        self._needs_reconnect = True

    def note_drop_words(self, utterance: int) -> None:
        if utterance in self._drop_word_events:
            self._ledger.append(
                "world",
                "provider.fault_injected",
                of="tts.drop_word_events",
                nth=utterance,
                us=self._drop_word_events[utterance],
            )

    def synthesize(
        self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> Any:
        stream = _StampedChunkedStream(tts=self, input_text=text, conn_options=conn_options)
        stream.served = serving(self._handles, voice=True)
        stream.agent = voice_agent() if stream.served is not None else None
        return stream

    def stream(self, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> Any:
        stream = _StampedSynthesizeStream(tts=self, conn_options=conn_options)
        stream.served = serving(self._handles, voice=True)
        stream.agent = voice_agent() if stream.served is not None else None
        return stream

    def _begin(self, served: tuple[int, int] | None, *, agent: str | None = None) -> _Synthesis:
        """A new utterance, spoken for the reply ``served`` names if a model call gave one."""
        self._utterances += 1
        self._last_utterance_seq = len(self._ledger.events)
        call = self._replies.serving.get(served) if served is not None else None
        handle = served[0] if served is not None else None
        if call is None and handle is not None:
            self._replies.application.setdefault(handle, self._utterances)
        return _Synthesis(
            self._utterances,
            self._ledger,
            self.table,
            self.sample_rate,
            self._letter_us,
            self._ttfb_by_utterance.get(self._utterances, self._ttfb_us),
            call=call,
            part=self._replies.next_part(call),
            handle=handle,
            agent=agent if call is None else None,
        )


def _push_pcm(emitter: Any, pcm: bytes, sample_rate: int) -> None:
    chunk = (sample_rate // 100) * 2  # 10 ms of int16 mono
    for i in range(0, len(pcm), chunk):
        emitter.push(pcm[i : i + chunk])


class _StampedChunkedStream(lk_tts.ChunkedStream):
    served: tuple[int, int] | None = None  # the speech handle and step it is spoken for
    agent: str | None = None  # the agent whose tts_node voices it

    @scripted("voice")
    async def _run(self, output_emitter: Any) -> None:
        tts = seams.voice_of(self)
        assert isinstance(tts, StampedTTS)
        output_emitter.initialize(
            request_id=utils.shortuuid("earful_tts_"),
            sample_rate=tts.sample_rate,
            num_channels=1,
            mime_type="audio/pcm",
        )
        with tts.activity.working():
            await tts.maybe_reconnect()
            synthesis = tts._begin(self.served, agent=self.agent)
            tts.note_drop_words(synthesis.number)
            try:
                pcm = b"".join(synthesis.render(word) for word in seams.input_text(self).split())
                if pcm:
                    await _sleep_until(synthesis.t0_us, synthesis.ttfb_us)
                    _push_pcm(output_emitter, pcm, tts.sample_rate)
                output_emitter.flush()
            except asyncio.CancelledError:
                tts.note_interrupted()
                raise
            finally:
                synthesis.finish()


class _StampedSynthesizeStream(lk_tts.SynthesizeStream):
    served: tuple[int, int] | None = None  # the speech handle and step it is spoken for
    agent: str | None = None  # the agent whose tts_node voices it

    @scripted("voice")
    async def _run(self, output_emitter: Any) -> None:
        tts = seams.voice_of(self)
        assert isinstance(tts, StampedTTS)
        output_emitter.initialize(
            request_id=utils.shortuuid("earful_tts_"),
            sample_rate=tts.sample_rate,
            num_channels=1,
            mime_type="audio/pcm",
            stream=True,
        )
        with tts.activity.working():
            pending = ""
            synthesis: _Synthesis | None = None

            async def push(words: list[str]) -> None:
                nonlocal synthesis
                for word in words:
                    first = synthesis is None
                    if synthesis is None:
                        await tts.maybe_reconnect()
                        synthesis = tts._begin(self.served, agent=self.agent)
                        tts.note_drop_words(synthesis.number)
                        seams.mark_started(self)
                    pcm = synthesis.render(word)
                    if first:
                        await _sleep_until(synthesis.t0_us, synthesis.ttfb_us)
                        output_emitter.start_segment(segment_id=utils.shortuuid("earful_segment_"))
                    _push_pcm(output_emitter, pcm, tts.sample_rate)

            try:
                async for data in seams.stream_input(self):
                    if isinstance(data, str):
                        pending += data
                        words = pending.split()
                        pending = words.pop() if words and not pending[-1].isspace() else ""
                        await push(words)
                    else:
                        await push(pending.split())
                        pending = ""
                        if synthesis is not None:
                            synthesis.finish()
                            synthesis = None
                            output_emitter.end_segment()
            except asyncio.CancelledError:
                tts.note_interrupted()
                raise
            finally:
                if synthesis is not None:
                    synthesis.finish()


__all__ = [
    "Claim",
    "Policy",
    "Replies",
    "Reply",
    "ScriptedLLM",
    "StampTable",
    "StampedTTS",
    "ToolCall",
    "UserSpeech",
    "WorldOrigin",
    "letters",
    "record_errors_in",
    "scripted",
    "scripted_call",
    "stop_recording_errors",
    "summarize_item",
    "vad_segments",
]
