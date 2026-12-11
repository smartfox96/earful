"""M2 rules d and f: tool calls and their results in a model context or final history."""

from __future__ import annotations

import json
import re
from typing import Any

from ..ledger import same_json_text
from .m2_context import TOOL_ITEMS as _TOOL_ITEMS
from .m2_context import M2Context
from .records import redact_forms
from .report import Finding
from .view import Shown, Speech, ToolInvocation, View

_TRUNC_SUFFIX = re.compile(
    r"(?:\s*(?:\.\.\.|…))?\s*(?:\[truncated\]|\(truncated\)|<truncated>)\s*$|(?:\s*(?:\.\.\.|…))+\s*$",
    re.IGNORECASE,
)


def fresh_handoff(
    view: View, shown: Shown, delivered: list[Speech]
) -> tuple[list[Speech], bool, int | None]:
    """If a receiving agent started a fresh context after a handoff or agent switch,
    scope delivered turns."""
    if not delivered:
        return delivered, False, None
    boundaries: list[int] = [int(b["seq"]) for b in view.handoffs if b["seq"] < shown.event["seq"]]
    ctx_agent = view.agent_of(shown.event) if shown.event["kind"] == "llm.request" else None
    if ctx_agent is not None:
        prev_other = [
            c
            for c in view.contexts
            if c.call is not None
            and c.event["seq"] < shown.event["seq"]
            and view.agent_of(c.event) not in (None, ctx_agent)
        ]
        if prev_other:
            last_other = prev_other[-1]
            boundaries.append(int(last_other.event["seq"]))
            for tool in view.tools.values():
                if (
                    tool.call_id is not None
                    and tool.outcome is not None
                    and tool.outcome["seq"] < shown.event["seq"]
                ):
                    asked = view.request_of.get(tool.call_id)
                    if asked is not None and asked.call == last_other.call:
                        boundaries.append(int(tool.outcome["seq"]))
    if not boundaries:
        return delivered, False, None
    present = shown.holds.present
    for boundary in sorted(set(boundaries), reverse=True):
        earlier = {s.index for s in delivered if s.delivery["seq"] < boundary}
        later = [s for s in delivered if s.delivery["seq"] > boundary]
        if (
            earlier
            and not (earlier & present)
            and (not present or present <= {s.index for s in later})
        ):
            return later, True, boundary
    return delivered, False, None


def _strip_truncation(text: str) -> str:
    return _TRUNC_SUFFIX.sub("", text.rstrip()).rstrip()


def _str_prefix_match(got: str, expected: str) -> bool:
    if got == expected:
        return True
    if not got.strip():
        return not expected.strip()
    stem = _strip_truncation(got)
    return bool(stem) and len(stem) <= len(expected) and expected.startswith(stem)


def _json_subset(got: Any, expected: Any) -> bool:
    if type(got) is not type(expected):
        return False
    if isinstance(got, dict):
        if expected and not got:
            return False
        return all(k in expected and _json_subset(v, expected[k]) for k, v in got.items())
    if isinstance(got, list):
        if expected and not got:
            return False
        if len(got) > len(expected):
            return False
        return all(_json_subset(g, e) for g, e in zip(got, expected, strict=False))
    if isinstance(got, str):
        return _str_prefix_match(got, expected)
    return bool(got == expected)


def _compact_matches(got: str, expected: str) -> bool:
    if not expected.strip():
        return not got.strip()
    if not got.strip():
        return False
    try:
        got_json = json.loads(got)
        exp_json = json.loads(expected)
    except ValueError:
        return _str_prefix_match(got, expected)
    if isinstance(got_json, (dict, list)) and isinstance(exp_json, (dict, list)):
        return _json_subset(got_json, exp_json)
    return _str_prefix_match(got, expected)


def _tool_output_matches(view: View, shown: dict[str, Any], expected: str) -> bool:
    if shown.get("context_op"):
        return True
    got = shown["output"]
    cp = view.context_policy
    forms = redact_forms(expected, cp)
    if got in forms:
        return True
    if cp.compact_tool_outputs and isinstance(got, str):
        return any(_compact_matches(got, f) for f in forms)
    return False


def _batch_still_running(view: View, call_id: str, cutoff_seq: int) -> bool:
    asked = view.request_of.get(call_id)
    if asked is None or asked.response is None:
        return False
    for tc in asked.response["data"]["tool_calls"]:
        sib_id = tc["call_id"]
        if sib_id == call_id or view.refusal(sib_id) is not None:
            continue
        sib = view.invocation_of.get(sib_id)
        if sib is None or sib.outcome is None or sib.outcome["seq"] >= cutoff_seq:
            return True
    return False


def _tool_call(
    view: View,
    context: M2Context,
    tool: ToolInvocation,
    call_id: str,
    later_turn: bool,
    owed: bool,
    after_close: bool = False,
) -> bool:
    """Rule d for one call a tool received; true if the context shows a stand-in result."""
    event = context.event
    requested_seq = event["data"].get("requested_seq")
    cutoff_seq = requested_seq if requested_seq is not None else event["seq"]
    if requested_seq is not None:
        cutoff_event = (
            view.events[cutoff_seq]
            if 0 <= cutoff_seq < len(view.events) and view.events[cutoff_seq]["seq"] == cutoff_seq
            else next((e for e in view.events if e["seq"] == cutoff_seq), event)
        )
        cutoff_t_us = cutoff_event["t_us"]
    else:
        cutoff_t_us = event["t_us"]
    done = tool.outcome if tool.outcome is not None and tool.outcome["seq"] < cutoff_seq else None
    returned = done if done is not None and done["kind"] == "tool.returned" else None
    if after_close:
        returned = None  # returned once the framework had ended the conversation
    calls = context.places("function_call", call_id)
    outputs = context.places("function_call_output", call_id)
    if (
        context.window_cutoff_seq is not None
        and tool.called["seq"] < context.window_cutoff_seq
        and not calls
        and not outputs
    ):
        return False  # evicted cleanly before the active sliding window / fresh handoff boundary
    is_livekit = view.header.get("framework", {}).get("name") == "livekit-agents"
    lone_livekit_call = is_livekit and bool(calls) and not outputs
    if returned and returned["t_us"] == cutoff_t_us and later_turn and not lone_livekit_call:
        returned = None
    handed_over = bool(returned and returned["data"].get("handoff"))
    if handed_over and not owed and not calls and not outputs:
        return False
    if not returned and not calls and not outputs:
        return False
    if event["kind"] == "llm.request" and not calls and not outputs:
        asked = view.request_of.get(call_id)
        asked_agent = view.agent_of(asked.request) if asked is not None else None
        ctx_agent = view.agent_of(event)
        if asked_agent is not None and ctx_agent is not None and asked_agent != ctx_agent:
            return False
        if returned is not None and _batch_still_running(view, call_id, cutoff_seq):
            return False
    context.used += [tool.called, done]
    seqs = tuple(e["seq"] for e in (tool.called, done, event) if e is not None)
    name = f"{tool.name} ({call_id})"
    state = "finished" if done is not None else "was called"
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
        return bool(outputs) and (done is None or done["kind"] == "tool.cancelled")
    shown = context.items[outputs[0]]
    if shown["is_error"] and handed_over:
        return True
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
    elif not _tool_output_matches(view, shown, returned["data"]["text"]):
        context.findings.append(
            Finding(
                "rule d",
                f"{name} returned {returned['data']['text']!r}, but the context "
                f"shows {shown['output']!r}",
                seqs,
            )
        )
    return False


def _owes_a_handoff(view: View, context: M2Context, tool: ToolInvocation) -> bool:
    done = tool.outcome
    if context.event["kind"] == "history.final" or done is None or not done["data"].get("handoff"):
        return True
    later = [
        c.request["seq"]
        for c in view.calls.values()
        if c.request["seq"] > done["seq"] and not c.request["data"].get("side")
    ]
    return bool(done["data"]["expects_reply"]) and context.event["seq"] == min(later, default=None)


def tool_calls(view: View, context: M2Context, by_request: dict[int, M2Context]) -> int:
    """Rule d: every tool call that returned is shown once, with its result. Counts stand-ins."""
    stand_ins = 0
    for tool in view.tools.values():
        if tool.called["seq"] > context.event["seq"]:
            continue
        if tool.call_id is None:
            _unlinked(view, context, tool)
            continue
        asked = view.request_of.get(tool.call_id)
        asked_in = by_request.get(asked.request["seq"]) if asked is not None else None
        prior_speeches: set[int] = set()
        if asked_in is not None:
            prior_speeches.update(asked_in.present)
        for seq, earlier in by_request.items():
            if seq >= context.event["seq"] or earlier.event["kind"] != "llm.request":
                continue
            earlier_call = view.calls.get(earlier.event["data"]["call"])
            if (
                earlier_call is not None
                and earlier_call.response is not None
                and earlier_call.response["seq"] < context.event["seq"]
            ):
                prior_speeches.update(earlier.present)
        same_handle = (
            asked is not None
            and context.event["kind"] == "llm.request"
            and context.event["data"].get("handle") is not None
            and context.event["data"].get("handle") == asked.request["data"].get("handle")
        )
        later_turn = (
            asked_in is not None and not same_handle and bool(context.present - prior_speeches)
        )
        owed = _owes_a_handoff(view, context, tool)
        after_close = (
            view.closed_us is not None
            and tool.outcome is not None
            and tool.outcome["t_us"] >= view.closed_us
        )
        stand_ins += _tool_call(view, context, tool, tool.call_id, later_turn, owed, after_close)
    return stand_ins


def _unlinked(view: View, context: M2Context, tool: ToolInvocation) -> None:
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


def _synthetic_call_ids(view: View, context: M2Context) -> set[str]:
    """Call IDs appearing in ``context`` as ``function_call`` items that the model never made."""
    seq = context.event["seq"]
    out: set[str] = set()
    for item in context.items:
        if item["type"] != "function_call":
            continue
        call_id = item["call_id"]
        asked = view.request_of.get(call_id)
        if asked is None or asked.answer["seq"] > seq:
            out.add(call_id)
    return out


def unrun_results(view: View, context: M2Context) -> int:
    """Rule d: a result for a call no tool had received. Counts the calls the framework refused."""
    refused = 0
    event = context.event
    cp = view.context_policy
    synthetic = _synthetic_call_ids(view, context)
    for index, item in enumerate(context.items):
        if item["type"] != "function_call_output":
            continue
        call_id = item["call_id"]
        invocation = view.invocation_of.get(call_id)
        if invocation is not None and invocation.called["seq"] < event["seq"]:
            continue  # judged with its call
        if item.get("context_op"):
            continue
        if invocation is None and not item["is_error"] and cp.allow_synthetic_tools:
            continue
        if invocation is None and call_id in synthetic:
            if cp.allow_synthetic_tools:
                continue
            context.unknown.append(
                (
                    "undeclared-context-transform",
                    (
                        f"item {index} is a synthetic tool output for {call_id!r}, a call the "
                        "model never made; set ContextPolicy(allow_synthetic_tools=True) or "
                        "mark it with earful.mark_context() if intentional"
                    ),
                )
            )
            continue
        if invocation is None and item["is_error"]:
            refused += 1
        elif invocation is None and item.get("name") not in view.witnessed_tools:
            context.unknown.append(
                (
                    "tool-unwitnessed",
                    f"no witnessed tool call is behind result {call_id!r}",
                )
            )
        else:
            context.findings.append(
                Finding(
                    "rule d",
                    f"item {index} is a result for {call_id!r}, a call no "
                    "witnessed tool had received",
                    (event["seq"],),
                )
            )
    return refused


def _same_arguments(shown: str, asked: str) -> bool:
    return same_json_text(shown, asked)


def as_asked(view: View, context: M2Context) -> None:
    """Rule f: a call item or a result item is of a call the model made, as it made it;
    uncorrelated synthetic tool calls require ``allow_synthetic_tools`` or ``context_op``."""
    event = context.event
    cp = view.context_policy
    for index, item in enumerate(context.items):
        if item["type"] not in _TOOL_ITEMS:
            continue
        call_id = item["call_id"]
        asked = view.request_of.get(call_id)
        if asked is None or asked.answer["seq"] > event["seq"]:
            if item["type"] == "function_call" and not item.get("context_op"):
                if cp.allow_synthetic_tools:
                    continue
                context.unknown.append(
                    (
                        "undeclared-context-transform",
                        (
                            f"item {index} is a synthetic tool call {item['name']} ({call_id!r}) "
                            "the model never made; set ContextPolicy(allow_synthetic_tools=True) "
                            "or mark it with earful.mark_context() if intentional"
                        ),
                    )
                )
            continue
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
