"""A scripted model's replies, and which reply a synthesized text belongs to."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from ...core.ledger import Ledger
from ...core.timebase import seconds, to_us
from ..clock import now_us
from ..timing import sleep_until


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


async def fragments(
    ledger: Ledger,
    call: int,
    reply: Reply,
    tool_calls: list[ToolCall],
    claims: list[dict[str, Any]],
    ttft: dict[int, int],
    durations: dict[int, int],
    replies: Replies,
) -> AsyncIterator[str]:
    ttft_us = ttft.get(call, to_us(reply.ttft))
    duration_us = max(durations.get(call, to_us(reply.duration)), ttft_us)
    ledger.append(
        "llm",
        "llm.response",
        call=call,
        text=reply.text,
        tool_calls=[dataclasses.asdict(t) for t in tool_calls],
        claims=claims,
        ttft_us=ttft_us,
        duration_us=duration_us,
    )
    replies.texts[call] = reply.text
    replies.tool_calls.update((t.call_id, call) for t in tool_calls if t.call_id is not None)
    t0 = now_us()
    await sleep_until(t0, ttft_us)
    step = 3
    chunks = range(0, len(reply.text), step)
    for n, i in enumerate(chunks):
        at_us = ttft_us + (duration_us - ttft_us) * n // max(len(chunks) - 1, 1)
        await sleep_until(t0, at_us)
        yield reply.text[i : i + step]
    await sleep_until(t0, duration_us)
