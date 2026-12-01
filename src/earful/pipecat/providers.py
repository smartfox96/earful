"""Scripted model service and provider re-exports for Pipecat."""

from __future__ import annotations

import json
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    Frame,
    FunctionCallCancelFrame,
    FunctionCallFromLLM,
    FunctionCallResultFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.llm_service import LLMService
from pipecat.services.settings import LLMSettings

from ..core.ledger import Ledger
from ..scripted.model import Policy, Replies, ToolCall, misfit
from ..scripted.parties.activity import Activity
from ..scripted.parties.model import claim_spans, fragments, identified_calls, reply_for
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
        elif isinstance(frame, FunctionCallCancelFrame) and direction is FrameDirection.DOWNSTREAM:
            self.cancelled_calls.add(frame.tool_call_id)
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
        items = summarize(
            messages,
            self.error_results,
            None,
            cancelled_calls=self.cancelled_calls | self._witness.cancelled_call_ids,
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
            context.get_messages(),
            self.error_results,
            None if is_side else self.memory,
            cancelled_calls=self.cancelled_calls | self._witness.cancelled_call_ids,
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


__all__ = [
    "IN_PROGRESS",
    "SAMPLE_RATE",
    "ScriptedLLM",
    "ScriptedSTT",
    "ScriptedUser",
    "StampedTTS",
    "summarize",
]
