"""A scripted model's replies, and which reply a synthesized text belongs to."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import (
    AsyncIterator,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ...core.ledger import Ledger
from ...core.timebase import seconds, to_us
from ..clock import now_us
from ..timing import sleep_until
from .faults import FaultPlan


@dataclass(frozen=True)
class ToolCall:
    """A tool call in a scripted reply. The scripted model assigns ``call_id`` if left out."""

    name: str
    arguments: str  # JSON text
    call_id: str | None = None


@dataclass(frozen=True)
class Claim:
    """A span of a reply that tells the user ``intent`` succeeded.
    Word indices are 0-based and inclusive; ``last_word=None`` means the reply's last word."""

    intent: str
    first_word: int = 0
    last_word: int | None = None


@dataclass(frozen=True)
class Reply:
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    ttft: float = 0.1  # time to first token
    duration: float = 0.3  # total generation time
    claims: tuple[Claim, ...] = ()

    def check_timing(self) -> None:
        seconds("ttft", self.ttft)
        seconds("duration", self.duration)
        if self.ttft > self.duration:
            raise ValueError(f"reply ttft {self.ttft} exceeds duration {self.duration}")


def _words(text: str) -> list[str]:
    return text.split()


@dataclass
class Replies:
    """Each reply the scripted model gave, by call, and the utterances spoken for each.
    Shared by the model and the voice of one run."""

    texts: dict[int, str] = field(default_factory=dict)
    serving: dict[tuple[int, int], int] = field(default_factory=dict)  # (handle, step) -> call
    tool_calls: dict[str, int] = field(default_factory=dict)  # tool call id -> its call
    application: dict[int, int] = field(default_factory=dict)  # handle -> its first utterance
    _parts: dict[int, int] = field(default_factory=dict)  # call -> utterances begun for it

    def next_part(self, call: int | None) -> int:
        """0-indexed part number of an utterance begun now for ``call``; 0 for direct speech."""
        if call is None:
            return 0
        part = self._parts.get(call, 0)
        self._parts[call] = part + 1
        return part


# A model policy: a pure function of the context, which it sees as item summaries.
Policy = Callable[[list[dict[str, Any]]], Reply]


offered_tools: ContextVar[tuple[dict[str, Any], ...]] = ContextVar(
    "earful_offered_tools", default=()
)
offered_tool_options: ContextVar[dict[str, Any] | None] = ContextVar(
    "earful_offered_tool_options", default=None
)


@contextmanager
def with_offered_tools(
    schemas: Sequence[dict[str, Any]],
    *,
    tool_choice: Any = None,
    parallel_tool_calls: Any = None,
) -> Iterator[None]:
    """Expose the current model call's tool schemas to a live recorder."""
    if (
        isinstance(tool_choice, dict)
        and tool_choice.get("type") == "function"
        and "function" not in tool_choice
        and "name" in tool_choice
    ):
        tool_choice = {"type": "function", "function": {"name": tool_choice["name"]}}
    options = {
        name: value
        for name, value in (
            ("tool_choice", tool_choice),
            ("parallel_tool_calls", parallel_tool_calls),
        )
        if value is not None
    }
    tools_token = offered_tools.set(tuple(schemas))
    options_token = offered_tool_options.set(options)
    try:
        yield
    finally:
        offered_tool_options.reset(options_token)
        offered_tools.reset(tools_token)


def misfit(call: ToolCall, takes: Iterable[str], needs: Iterable[str]) -> str | None:
    """Why the arguments of ``call`` do not fit a tool with these parameters, or None."""
    try:
        given = json.loads(call.arguments)
    except ValueError:
        given = None
    if not isinstance(given, dict):
        return (
            f"the scripted model called {call.name!r} with arguments that are not a JSON "
            f"object: {call.arguments!r}"
        )
    takes, needs = sorted(takes), sorted(needs)
    if set(given) <= set(takes) and set(needs) <= set(given):
        return None
    return (
        f"the scripted model called {call.name!r} with the arguments {sorted(given)}; "
        f"the tool takes {takes} and needs {needs}"
    )


def reply_for(policy: Policy, items: list[dict[str, Any]], errors: list[str], call: int) -> Reply:
    try:
        reply = policy(items)
        reply.check_timing()
        return reply
    except Exception as exc:
        errors.append(f"policy raised on call {call}: {type(exc).__name__}: {exc}")
        raise


def identified_calls(
    call: int, calls: tuple[ToolCall, ...], used: set[str], errors: list[str]
) -> Iterator[ToolCall]:
    for n, tool in enumerate(calls, 1):
        call_id = tool.call_id if tool.call_id is not None else f"call-{call}-{n}"
        if call_id in used:
            errors.append(f"call {call}: the policy reused tool call id {call_id!r}")
        used.add(call_id)
        yield tool if tool.call_id is not None else dataclasses.replace(tool, call_id=call_id)


def claim_spans(reply: Reply, call: int, errors: list[str] | None = None) -> list[dict[str, Any]]:
    words = _words(reply.text)
    claims = []
    for claim in reply.claims:
        last = len(words) - 1 if claim.last_word is None else claim.last_word
        if errors is not None and not 0 <= claim.first_word <= last < len(words):
            errors.append(f"call {call}: claim {claim} does not fit reply {reply.text!r}")
            continue
        claims.append({"intent": claim.intent, "first_word": claim.first_word, "last_word": last})
    return claims


@dataclass(frozen=True)
class ToolSpec:
    """Normalized description of an offered tool for scripted-call validation."""

    name: str
    properties: frozenset[str] | None = None
    required: frozenset[str] = frozenset()


def _unserved(tool_choice: Any, parallel: Any, calls: Sequence[ToolCall]) -> str | None:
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
        fn = tool_choice.get("function")
        wanted = fn.get("name") if isinstance(fn, dict) else tool_choice.get("name")
        if not names or any(name != wanted for name in names):
            return (
                f"the request asked for a call of {wanted!r}, and the scripted model called {names}"
            )
    if parallel is False and len(names) > 1:
        return f"the request allowed one tool call at a time, and the scripted model called {names}"
    return None


def validate_tool_calls(
    calls: Sequence[ToolCall],
    *,
    registered: AbstractSet[str] | None = None,
    has_catchall: bool = False,
    offered: Mapping[str, ToolSpec] | None = None,
    offer_owner: str = "agent",
    tool_choice: Any = None,
    parallel_tool_calls: Any = None,
) -> list[str]:
    """Validate scripted tool calls against registered/offered tools and request constraints."""
    errors: list[str] = []
    for call in calls:
        if registered is not None and not has_catchall and call.name not in registered:
            errors.append(
                f"the scripted model called {call.name!r}, which the bot has not registered; "
                f"it has {sorted(registered)}"
            )
            continue
        if offered is not None:
            spec = offered.get(call.name)
            if spec is None:
                errors.append(
                    f"the scripted model called {call.name!r}, which the {offer_owner} does not "
                    f"offer; it offers {sorted(offered)}"
                )
            elif spec.properties is not None:
                wrong = misfit(call, spec.properties, spec.required)
                if wrong is not None:
                    errors.append(wrong)
    unserved = _unserved(tool_choice, parallel_tool_calls, calls)
    if unserved is not None:
        errors.append(unserved)
    return errors


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(len(text.split()), (len(text) + 3) // 4)


def estimate_usage(
    items: Sequence[Mapping[str, Any]],
    text: str,
    tool_calls: Sequence[ToolCall],
) -> dict[str, int]:
    """Deterministic integer token counts for a scripted model call."""
    input_tokens = 0
    for item in items:
        kind = item.get("type")
        if kind == "message":
            input_tokens += 4 + _estimate_tokens(str(item.get("text") or ""))
        elif kind == "function_call":
            input_tokens += (
                4
                + _estimate_tokens(str(item.get("name") or ""))
                + _estimate_tokens(str(item.get("arguments") or ""))
            )
        elif kind == "function_call_output":
            input_tokens += 4 + _estimate_tokens(str(item.get("output") or ""))
    output_tokens = _estimate_tokens(text)
    for call in tool_calls:
        output_tokens += 4 + _estimate_tokens(call.name) + _estimate_tokens(call.arguments)
    return {"input_tokens": input_tokens, "output_tokens": output_tokens}


@dataclass(frozen=True)
class PreparedReply:
    """Effective response after applying declared LLM delays and faults."""

    text: str
    tool_calls: list[ToolCall]
    claims: list[dict[str, Any]]
    ttft_us: int
    duration_us: int
    usage: dict[str, int]
    chunks: tuple[tuple[int, str], ...]
    stall_us: int | None = None
    incomplete: bool = False
    fault_injected: tuple[str, int, int | None] | None = None


def prepare_reply(
    call: int,
    reply: Reply,
    tool_calls: list[ToolCall],
    claims: list[dict[str, Any]],
    items: Sequence[Mapping[str, Any]],
    *,
    ttft: Mapping[int, int],
    durations: Mapping[int, int],
    faults: FaultPlan | None = None,
) -> PreparedReply:
    """Apply declared LLM timing overrides and faults, and compute deterministic usage."""
    ttft_us = ttft.get(call, to_us(reply.ttft))
    duration_us = max(durations.get(call, to_us(reply.duration)), ttft_us)
    step = 3
    indices = range(0, len(reply.text), step)
    raw_chunks = [
        (
            ttft_us + (duration_us - ttft_us) * n // max(len(indices) - 1, 1),
            reply.text[i : i + step],
        )
        for n, i in enumerate(indices)
    ]

    eff_text = reply.text
    eff_calls = list(tool_calls)
    eff_claims = list(claims)
    eff_chunks = raw_chunks
    stall_us: int | None = None
    incomplete = False
    fault_injected: tuple[str, int, int | None] | None = None

    if faults is not None:
        if call in faults.llm_tool_only and eff_calls:
            eff_text = ""
            eff_chunks = []
            eff_claims = []
            fault_injected = ("llm.tool_only", call, None)
        elif call in faults.llm_cancelled_stream and (reply.text or eff_calls):
            cancel_us = faults.llm_cancelled_stream[call]
            if cancel_us is None:
                kept = raw_chunks[:1]
            elif cancel_us == 0:
                kept = []
            else:
                kept = [(at, chunk) for at, chunk in raw_chunks if at <= ttft_us + cancel_us]
            eff_text = "".join(chunk for _, chunk in kept)
            emitted_words = len(_words(eff_text))
            eff_claims = [
                {**claim, "last_word": min(claim["last_word"], emitted_words - 1)}
                for claim in eff_claims
                if claim["first_word"] < emitted_words
            ]
            eff_calls = []
            eff_chunks = kept
            incomplete = True
            fault_injected = ("llm.cancelled_stream", call, cancel_us)
        elif call in faults.llm_stall:
            stall_us = faults.llm_stall[call]

    usage = estimate_usage(items, eff_text, eff_calls)
    return PreparedReply(
        text=eff_text,
        tool_calls=eff_calls,
        claims=eff_claims,
        ttft_us=ttft_us,
        duration_us=duration_us,
        usage=usage,
        chunks=tuple(eff_chunks),
        stall_us=stall_us,
        incomplete=incomplete,
        fault_injected=fault_injected,
    )


async def fragments(
    ledger: Ledger,
    call: int,
    reply: Reply,
    tool_calls: list[ToolCall],
    claims: list[dict[str, Any]],
    ttft: dict[int, int],
    durations: dict[int, int],
    replies: Replies,
    *,
    items: Sequence[Mapping[str, Any]] = (),
    faults: FaultPlan | None = None,
    prepared: PreparedReply | None = None,
) -> AsyncIterator[str]:
    eff = (
        prepared
        if prepared is not None
        else prepare_reply(
            call, reply, tool_calls, claims, items, ttft=ttft, durations=durations, faults=faults
        )
    )
    if eff.fault_injected is not None:
        of, nth, us = eff.fault_injected
        ledger.append("world", "provider.fault_injected", of=of, nth=nth, us=us)
    ledger.append(
        "llm",
        "llm.response",
        call=call,
        text=eff.text,
        tool_calls=[dataclasses.asdict(t) for t in eff.tool_calls],
        claims=eff.claims,
        ttft_us=eff.ttft_us,
        duration_us=eff.duration_us,
        usage=eff.usage,
    )
    replies.texts[call] = eff.text
    replies.tool_calls.update((t.call_id, call) for t in eff.tool_calls if t.call_id is not None)
    t0 = now_us()
    await sleep_until(t0, eff.ttft_us)
    stalled = False
    for n, (at_us, chunk) in enumerate(eff.chunks):
        offset = eff.stall_us if (stalled and eff.stall_us is not None) else 0
        await sleep_until(t0, at_us + offset)
        yield chunk
        if n == 0 and eff.stall_us is not None:
            ledger.append(
                "world", "provider.fault_injected", of="llm.stall", nth=call, us=eff.stall_us
            )
            await sleep_until(t0, at_us + eff.stall_us)
            stalled = True
    if not stalled and eff.stall_us is not None:
        ledger.append("world", "provider.fault_injected", of="llm.stall", nth=call, us=eff.stall_us)
        await sleep_until(t0, eff.ttft_us + eff.stall_us)
        stalled = True
    if not eff.incomplete:
        await sleep_until(t0, eff.duration_us + (eff.stall_us or 0))
