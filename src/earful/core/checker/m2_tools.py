"""M2 rules d and f: tool calls and their results in a model context or final history."""

from __future__ import annotations

import json
from typing import Any

from .report import Finding
from .view import ToolInvocation, View

_TOOL_ITEMS = {"function_call": "call", "function_call_output": "result"}


def _tool_call(
    context: Any,
    tool: ToolInvocation,
    call_id: str,
    later_turn: bool,
    owed: bool,
    after_close: bool = False,
) -> bool:
    """Rule d for one call a tool received; true if the context shows a stand-in result."""
    event = context.event
    done = tool.outcome if tool.outcome is not None and tool.outcome["seq"] < event["seq"] else None
    returned = done if done is not None and done["kind"] == "tool.returned" else None
    if after_close:
        returned = None  # returned once the framework had ended the conversation
    calls = context.places("function_call", call_id)
    outputs = context.places("function_call_output", call_id)
    if returned and returned["t_us"] == event["t_us"] and later_turn:
        # Requested for a later turn the instant the tool returned: no order is owed.
        returned = None
    handed_over = bool(returned and returned["data"].get("handoff"))
    if handed_over and not owed and not calls and not outputs:
        return False  # the application builds the context of the agent handed over to
    if not returned and not calls and not outputs:
        return False
    context.used += [tool.called, done]
    seqs = tuple(e["seq"] for e in (tool.called, done, event) if e is not None)
    name = f"{tool.name} ({call_id})"
    state = "finished" if done is not None else "was called"
    # Only a call that returned is owed its call and result; none may be shown twice.
    if len(calls) > 1 or len(outputs) > 1 or (returned and (not calls or not outputs)):
        context.findings.append(
            Finding(
                "rule d",
                f"{name} {state} before this context, which holds "
                f"{len(calls)} call item(s) and {len(outputs)} result item(s) for it",
                seqs,
            )
        )
        return False
    if calls and outputs and outputs[0] < calls[0]:
        context.findings.append(
            Finding("rule d", f"the result of {name} comes before its call", seqs)
        )
    if not returned:
        # A result shown for a running or cancelled call is a stand-in and is not judged.
        return bool(outputs) and (done is None or done["kind"] == "tool.cancelled")
    shown = context.items[outputs[0]]
    if shown["is_error"] and handed_over:
        return True  # the framework's account of a handoff it did not make
    if shown["is_error"]:
        context.findings.append(
            Finding(
                "rule d", f"{name} returned normally, but its result is marked as an error", seqs
            )
        )
    if returned["data"]["text"] is None:
        context.unknown.append(
            ("no-stable-text", f"the value {name} returned has no stable text form to compare")
        )
    elif shown["output"] != returned["data"]["text"]:
        context.findings.append(
            Finding(
                "rule d",
                f"{name} returned {returned['data']['text']!r}, but the context "
                f"shows {shown['output']!r}",
                seqs,
            )
        )
    return False


def _owes_a_handoff(view: View, context: Any, tool: ToolInvocation) -> bool:
    """Whether ``context`` is owed a call that handed the session over: the model call that
    follows it up, if it asked for one, and the final history."""
    done = tool.outcome
    if context.event["kind"] == "history.final" or done is None or not done["data"].get("handoff"):
        return True
    later = [c.request["seq"] for c in view.calls.values() if c.request["seq"] > done["seq"]]
    return bool(done["data"]["expects_reply"]) and context.event["seq"] == min(later, default=None)


def tool_calls(view: View, context: Any, by_request: dict[int, Any]) -> int:
    """Rule d: every tool call that returned is shown once, with its result. Counts stand-ins."""
    stand_ins = 0
    for tool in view.tools.values():
        if tool.called["seq"] > context.event["seq"]:
            continue
        if tool.call_id is None:
            _unlinked(view, context, tool)
            continue
        asked = view.request_of.get(tool.call_id)
        asked_in = by_request[asked.request["seq"]] if asked is not None else None
        later_turn = asked_in is not None and bool(context.present - asked_in.present)
        owed = _owes_a_handoff(view, context, tool)
        after_close = (
            view.closed_us is not None
            and tool.outcome is not None
            and tool.outcome["t_us"] >= view.closed_us
        )
        stand_ins += _tool_call(context, tool, tool.call_id, later_turn, owed, after_close)
    return stand_ins


def _unlinked(view: View, context: Any, tool: ToolInvocation) -> None:
    """Rule d cannot follow a tool that ran without a call id if the model asked for a call of
    it that nothing else answered. With no such call, the application ran it itself."""
    asked = [
        call_id
        for call_id, call in view.asked.items()
        if call["name"] == tool.name
        and call_id not in view.invocation_of
        and view.refusal(call_id) is None
    ]
    if asked:
        why = f"{tool.name} ran without a call id to link it to call {asked[0]!r}"
        context.unknown.append(("tool-unwitnessed", why))


def unrun_results(view: View, context: Any) -> int:
    """Rule d: a result for a call no tool had received. Counts the calls the framework refused."""
    refused = 0
    event = context.event
    for index, item in enumerate(context.items):
        if item["type"] != "function_call_output":
            continue
        invocation = view.invocation_of.get(item["call_id"])
        if invocation is not None and invocation.called["seq"] < event["seq"]:
            continue  # judged with its call
        if invocation is None and item["is_error"]:
            # The framework answered a call no tool received: its own account, not judged.
            refused += 1
        elif invocation is None and item.get("name") not in view.witnessed_tools:
            context.unknown.append(
                (
                    "tool-unwitnessed",
                    f"no witnessed tool call is behind result {item['call_id']!r}",
                )
            )
        else:
            context.findings.append(
                Finding(
                    "rule d",
                    f"item {index} is a result for {item['call_id']!r}, a call no "
                    "witnessed tool had received",
                    (event["seq"],),
                )
            )
    return refused


def _same_arguments(shown: str, asked: str) -> bool:
    """Whether two argument texts are equal, as text or as JSON written out again."""
    if shown == asked:
        return True
    try:
        return bool(json.loads(shown) == json.loads(asked))
    except ValueError:
        return False


def as_asked(view: View, context: Any) -> None:
    """Rule f: a call item or a result item is of a call the model made, as it made it."""
    event = context.event
    for index, item in enumerate(context.items):
        if item["type"] not in _TOOL_ITEMS:
            continue
        call_id = item["call_id"]
        asked = view.request_of.get(call_id)
        if asked is None or asked.answer["seq"] > event["seq"]:
            if item["type"] == "function_call":
                context.findings.append(
                    Finding(
                        "rule f",
                        f"item {index} is {item['name']} ({call_id!r}), a call the model "
                        "had not made",
                        (event["seq"],),
                    )
                )
            continue  # a result for such a call is rule d's
        made = view.asked[call_id]
        context.used.append(asked.answer)
        seqs = (asked.answer["seq"], event["seq"])
        if item["type"] == "function_call":
            if item["name"] != made["name"] or not _same_arguments(
                item["arguments"], made["arguments"]
            ):
                context.findings.append(
                    Finding(
                        "rule f",
                        f"item {index} shows the call {call_id!r} as {item['name']} with "
                        f"arguments {item['arguments']!r}; the model asked for {made['name']} "
                        f"with {made['arguments']!r}",
                        seqs,
                    )
                )
        elif item["name"] is not None and item["name"] != made["name"]:
            context.findings.append(
                Finding(
                    "rule f",
                    f"item {index} is a result named {item['name']!r} for the call {call_id!r}, "
                    f"which the model made to {made['name']!r}",
                    seqs,
                )
            )
