"""Scripted model service and provider re-exports for Pipecat."""

from __future__ import annotations

import json
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.frames.frames import (
    Frame,
    FunctionCallCancelFrame,
    FunctionCallFromLLM,
    FunctionCallResultFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    LLMUpdateSettingsFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings

from ..core.ledger import Ledger
from ..scripted.model import Policy, Replies
from ..scripted.parties.activity import Activity
from ..scripted.parties.faults import FaultPlan
from ..scripted.parties.model import (
    claim_spans,
    fragments,
    identified_calls,
    prepare_reply,
    reply_for,
    validate_tool_calls,
    with_offered_tools,
)
from . import seams
from .memory import CALL, IN_PROGRESS, Memory, summarize
from .tools import ToolWitness
from .user import ScriptedSTT, ScriptedUser
from .voice import SAMPLE_RATE, StampedTTS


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
        faults: FaultPlan | None = None,
        allow_dynamic_tools: bool = False,
    ) -> None:
        self.error_results: dict[str, str] = {}
        self.cancelled_calls: set[str] = set()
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
        self._faults = faults
        self._allow_dynamic_tools = allow_dynamic_tools
        self._call_ids: set[str] = set()
        self._missing_calls: set[str] = set()
        self._calls = 0
        self._explicit: dict[str | None, Any] = {}
        self._advertised: dict[str, Any] = {}
        self._in_context_sync = False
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
            self._witness.wrap(handler),
            cancel_on_interruption=cancel_on_interruption,
            timeout_secs=timeout_secs,
            cancellable_by_llm=cancellable_by_llm,
        )
        if not self._in_context_sync:
            self._explicit[function_name] = self._witness.original(handler)
            self._publish_tools()

    def register_direct_function(
        self,
        handler: Any,
        *,
        cancel_on_interruption: bool | None = None,
        timeout_secs: float | None = None,
    ) -> None:
        name = DirectFunctionWrapper(handler).name
        super().register_direct_function(
            self._witness.wrap(handler, direct=True),
            cancel_on_interruption=cancel_on_interruption,
            timeout_secs=timeout_secs,
        )
        if not self._in_context_sync:
            self._explicit[name] = self._witness.original(handler)
            self._publish_tools()

    def unregister_function(self, function_name: str | None) -> None:
        super().unregister_function(function_name)
        self._forget_tool(function_name)

    def unregister_direct_function(self, handler: Any) -> None:
        super().unregister_direct_function(handler)
        self._forget_tool(DirectFunctionWrapper(handler).name)

    def _forget_tool(self, name: str | None) -> None:
        self._explicit.pop(name, None)
        if name is not None:
            self._advertised.pop(name, None)
        self._publish_tools()

    def _publish_tools(self, advertised: Any = None) -> None:
        builtins = seams.builtin_tool_names(self)
        names = {
            name or "*"
            for name in self._explicit.keys() | self._advertised.keys()
            if name not in builtins
        }
        self._witness.publish(names, advertised)
        if self.listed is not None and not self._allow_dynamic_tools:
            new = sorted(names - self.listed)
            if new:
                self._witness.refusal = (
                    f"the bot registered {new[0]!r} after bot() returned, so the run's header "
                    "does not list it; dynamically registered handlers cannot be tested"
                )

    def witness_tools(self, advertised: Any) -> None:
        self._advertised = self._witness.advertised(advertised)
        for name, handler in self._advertised.items():
            if name in self._explicit and handler != self._explicit[name]:
                owner = "entrypoint" if self._allow_dynamic_tools else "bot()"
                self._witness.refusal = (
                    f"{owner} registered {name!r} ahead of a different handler advertised "
                    f"by the pipeline; Pipecat would call {owner}'s handler in its place"
                )
                break
        self._publish_tools(advertised)

    def note_missing_call(self, call_id: str) -> None:
        if call_id:
            self._missing_calls.add(call_id)
            self._witness.failed_call_ids.add(call_id)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if not isinstance(frame, LLMContextFrame):
            await super().process_frame(frame, direction)
            if (
                isinstance(frame, LLMUpdateSettingsFrame)
                and frame.service is not None
                and frame.service is not self
            ):
                return
            await self.push_frame(frame, direction)
            return
        self.witness_tools(frame.context.tools)
        if self._witness.refusal:
            return
        self._in_context_sync = True
        try:
            await super().process_frame(frame, direction)
        finally:
            self._in_context_sync = False
        self._advertised = {
            name: handler for name, handler in self._advertised.items() if self.has_function(name)
        }
        self._publish_tools(frame.context.tools)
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
            and (frame.error or frame.tool_call_id in self._missing_calls)
        ):
            self.error_results[frame.tool_call_id] = json.dumps(frame.result, ensure_ascii=False)
        elif isinstance(frame, FunctionCallCancelFrame) and direction is FrameDirection.DOWNSTREAM:
            self.cancelled_calls.add(frame.tool_call_id)
        await super().push_frame(frame, direction)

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
        items = summarize(
            messages,
            self.error_results,
            None,
            cancelled_calls=self.cancelled_calls | self._witness.cancelled_call_ids,
            failed_calls=self._witness.failed_call_ids,
        )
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
        prepared = prepare_reply(
            call,
            reply,
            [],
            claims,
            items,
            ttft=self._ttft_us,
            durations=self._duration_us,
            faults=self._faults,
        )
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
                items=items,
                faults=self._faults,
                prepared=prepared,
            ):
                chunks.append(text)
        await self.start_llm_usage_metrics(
            seams.token_usage(prepared.usage["input_tokens"], prepared.usage["output_tokens"])
        )
        return "".join(chunks)

    async def _generate(self, context: LLMContext, call: int) -> None:
        is_side = self.memory is not None and not self.memory.is_primary_context(context)
        items = summarize(
            context.get_messages(),
            self.error_results,
            None if is_side else self.memory,
            cancelled_calls=self.cancelled_calls | self._witness.cancelled_call_ids,
            failed_calls=self._witness.failed_call_ids,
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
        with with_offered_tools(
            seams.openai_tool_schemas(context),
            tool_choice=seams.context_tool_choice(context),
        ):
            reply = reply_for(self._policy, items, self._errors, call)
        tool_calls = list(identified_calls(call, reply.tool_calls, self._call_ids, self._errors))
        for wrong in validate_tool_calls(
            tool_calls,
            registered=self._witness.names,
            has_catchall="*" in self._witness.names,
            offered=seams.offered_tool_specs(context),
            offer_owner="context",
            tool_choice=seams.context_tool_choice(context),
        ):
            self._errors.append(f"call {call}: {wrong}")
        claims = claim_spans(reply, call)
        prepared = prepare_reply(
            call,
            reply,
            tool_calls,
            claims,
            items,
            ttft=self._ttft_us,
            durations=self._duration_us,
            faults=self._faults,
        )
        async for text in fragments(
            self._ledger,
            call,
            reply,
            tool_calls,
            claims,
            self._ttft_us,
            self._duration_us,
            self.replies,
            items=items,
            faults=self._faults,
            prepared=prepared,
        ):
            await self.push_frame(LLMTextFrame(text))
        await self.start_llm_usage_metrics(
            seams.token_usage(prepared.usage["input_tokens"], prepared.usage["output_tokens"])
        )
        if prepared.tool_calls:
            for t in prepared.tool_calls:
                if t.call_id and not self.has_function(t.name) and "*" not in self._witness.names:
                    self._missing_calls.add(t.call_id)
            await self.run_function_calls(
                [
                    FunctionCallFromLLM(
                        function_name=t.name,
                        tool_call_id=t.call_id or "",
                        arguments=json.loads(t.arguments),
                        context=context,
                    )
                    for t in prepared.tool_calls
                ]
            )


__all__ = [
    "IN_PROGRESS",
    "SAMPLE_RATE",
    "ScriptedLLM",
    "ScriptedSTT",
    "ScriptedUser",
    "StampedTTS",
    "summarize",
]
