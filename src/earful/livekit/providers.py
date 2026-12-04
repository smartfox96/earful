"""Scripted LLM and TTS for a real AgentSession.
Authors give times in seconds; the providers compute in integer microseconds."""

from __future__ import annotations

from typing import Any, NoReturn

from livekit.agents import llm as lk_llm

from ..core.ledger import Ledger
from ..scripted.model import Claim, Policy, Replies, Reply, ToolCall
from ..scripted.parties.activity import Activity
from ..scripted.parties.faults import FaultPlan
from ..scripted.parties.model import (
    _unserved,
    claim_spans,
    fragments,
    identified_calls,
    prepare_reply,
    reply_for,
    validate_tool_calls,
    with_offered_tools,
)
from ..scripted.provider_errors import (
    record_errors_in,
    scripted,
    stop_recording_errors,
)
from ..scripted.voice import StampTable, letters
from ..scripted.world import Turn, UserSpeech, WorldOrigin, vad_segments
from . import seams
from .memory import EXTRA, Handles, Memory, node_agent, serving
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
        faults: FaultPlan | None = None,
        handles: Handles | None = None,
        delivered: list[tuple[int, str]] | None = None,
    ) -> None:
        super().__init__()
        self._ledger = ledger
        self._policy = policy
        self._errors = errors
        # Model call (from 1) -> a delay the scenario declared, in place of the reply's own.
        self._ttft_us, self._duration_us = dict(ttft_us or {}), dict(duration_us or {})
        self._faults = faults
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
        stream.asked = (
            seams.normalize_option(tool_choice),
            seams.normalize_option(parallel_tool_calls),
        )
        stream.served = served
        stream.agent = node_agent() if served is not None else None
        return stream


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
        with with_offered_tools(
            seams.openai_tool_schemas(self.tools),
            tool_choice=self.asked[0],
            parallel_tool_calls=self.asked[1],
        ):
            reply = reply_for(model._policy, items, model._errors, call)
        model._errors += [
            f"call {call}: {wrong}"
            for wrong in validate_tool_calls(
                reply.tool_calls,
                offered=seams.offered_tool_specs(self.tools),
                offer_owner="agent",
                tool_choice=self.asked[0],
                parallel_tool_calls=self.asked[1],
            )
        ]
        claims = claim_spans(reply, call, model._errors)
        tool_calls = list(identified_calls(call, reply.tool_calls, model._call_ids, model._errors))
        prepared = prepare_reply(
            call,
            reply,
            tool_calls,
            claims,
            items,
            ttft=model._ttft_us,
            durations=model._duration_us,
            faults=model._faults,
        )
        usage = seams.completion_usage(
            prepared.usage["input_tokens"], prepared.usage["output_tokens"]
        )
        total_chunks = len(prepared.chunks)
        emitted_usage = False
        with model.activity.working():
            idx = 0
            async for text in fragments(
                model._ledger,
                call,
                reply,
                tool_calls,
                claims,
                model._ttft_us,
                model._duration_us,
                model.replies,
                items=items,
                faults=model._faults,
                prepared=prepared,
            ):
                idx += 1
                attach_usage = usage if (not prepared.tool_calls and idx == total_chunks) else None
                if attach_usage is not None:
                    emitted_usage = True
                self._chunk(call, content=text, is_side=is_side, usage=attach_usage)
        extra = {} if is_side else {EXTRA: call}
        if prepared.tool_calls:
            emitted_usage = True
            self._chunk(
                call,
                tool_calls=[
                    lk_llm.FunctionToolCall(
                        name=t.name, arguments=t.arguments, call_id=t.call_id or "", extra=extra
                    )
                    for t in prepared.tool_calls
                ],
                is_side=is_side,
                usage=usage,
            )
        if not emitted_usage:
            self._chunk(call, content="", is_side=is_side, usage=usage)

    def _chunk(
        self,
        call: int,
        *,
        content: str | None = None,
        tool_calls: Any = None,
        is_side: bool = False,
        usage: Any = None,
    ) -> None:
        # The framework copies a chunk's extra data onto the message it stores for the reply.
        delta = lk_llm.ChoiceDelta(
            role="assistant",
            content=content,
            tool_calls=tool_calls or [],
            extra={} if is_side else {EXTRA: call},
        )
        seams.send_event(
            self, lk_llm.ChatChunk(id=f"scripted-llm-{call}", delta=delta, usage=usage)
        )


__all__ = [
    "Claim",
    "Policy",
    "Replies",
    "Reply",
    "ScriptedLLM",
    "StampTable",
    "ToolCall",
    "Turn",
    "UserSpeech",
    "WorldOrigin",
    "_unserved",
    "letters",
    "record_errors_in",
    "stop_recording_errors",
    "vad_segments",
]
