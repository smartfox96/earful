"""M2. Turn integrity: each model call is shown the conversation that happened, in order."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import m2_tools
from . import policy as policies
from .memory import Holds, Item
from .records import plain
from .report import ContractResult, Finding, result, verdict
from .view import Event, Shown, Speech, View

_TOOL_ITEMS = {"function_call": "call", "function_call_output": "result"}


@dataclass
class _Context:
    """A model context or the final history, and what the rules find in it."""

    label: str
    event: Event
    items: list[Item]
    delivered: list[Speech]  # the transcripts delivered before it was requested
    holds: Holds
    findings: list[Finding] = field(default_factory=list)
    unknown: list[tuple[str, str]] = field(default_factory=list)  # code, why not compared
    used: list[Event | None] = field(default_factory=list)

    @property
    def present(self) -> set[int]:
        return self.holds.present

    def places(self, kind: str, call_id: str) -> list[int]:
        return [
            index
            for index, item in enumerate(self.items)
            if item["type"] == kind and item["call_id"] == call_id
        ]


def _fresh_handoff(view: View, shown: Shown, delivered: list[Speech]) -> tuple[list[Speech], bool]:
    """If a receiving agent started a fresh context after a handoff, scope delivered turns."""
    if not view.handoffs or not delivered:
        return delivered, False
    present = shown.holds.present
    for boundary in reversed(view.handoffs):
        if boundary["seq"] >= shown.event["seq"]:
            continue
        earlier = {s.index for s in delivered if s.delivery["seq"] < boundary["seq"]}
        later = [s for s in delivered if s.delivery["seq"] > boundary["seq"]]
        if (
            earlier
            and not (earlier & present)
            and (not present or present <= {s.index for s in later})
        ):
            return later, True
    return delivered, False


def _user_text(view: View, context: _Context) -> None:
    """Rule a: the user text is the delivered transcripts, whole and in order."""
    by_index = {s.index: s for s in view.speeches}
    for index in context.holds.stray:
        text = context.items[index].get("text")
        context.findings.append(
            Finding(
                "rule a",
                f"item {index} holds user text that belongs to no delivered speech: {text!r}",
                (context.event["seq"],),
            )
        )
    seen: list[int] = []
    for index, item in enumerate(context.items):
        if item["type"] != "message" or item.get("role") != "user":
            continue
        speeches = item.get("speeches", [])
        if not speeches:
            continue
        expected = plain(" ".join(by_index[s].transcript for s in speeches))
        got = plain(item.get("text"))
        if got != expected:
            context.findings.append(
                Finding(
                    "rule a",
                    f"item {index} holds {got!r}, but its speeches {speeches} said {expected!r}",
                    (context.event["seq"],),
                )
            )
        seen.extend(speeches)
    if seen != sorted(seen) or len(seen) != len(set(seen)):
        context.findings.append(
            Finding(
                "rule a",
                f"user speeches appear duplicated or out of order: {seen}",
                (context.event["seq"],),
            )
        )


def _no_loss(view: View, policy: policies.M2, context: _Context) -> None:
    """Rule b: a delivered transcript is not lost once the user's turn can be over."""
    event = context.event
    for speech in context.delivered:
        if speech.index in context.present or speech.backchannel or not speech.words:
            continue
        context.used.append(speech.delivery)
        late = event["t_us"] - view.turn_over_us(speech)
        if late > policy.user_commit_lag_us:
            context.findings.append(
                Finding(
                    "rule b",
                    f"the turn of speech {speech.index} was over {late} us before "
                    "this context, which does not hold its transcript",
                    (speech.delivery["seq"], event["seq"]),
                )
            )


def _replies(view: View, context: _Context) -> None:
    """Rule c: the assistant messages are the scripted speech, one to one and in order."""
    event = context.event
    if context.holds.unsaid:
        texts = [repr(context.items[i].get("text")) for i in context.holds.unsaid]
        context.findings.append(
            Finding(
                "rule c",
                "assistant message(s) with text outside any spoken reply: " + ", ".join(texts),
                (event["seq"],),
            )
        )
    by_key = view.spoken_by_key
    order: list[tuple[int, int, str]] = []
    for key, entries in context.holds.said.items():
        spoken = by_key.get(key)
        if spoken is None or spoken.born["seq"] >= event["seq"]:
            context.findings.append(
                Finding("rule c", f"{key} appears before it was generated", (event["seq"],))
            )
            continue
        remembered = context.holds.remembered(key)
        if not plain(spoken.text).startswith(plain(remembered)):
            context.findings.append(
                Finding(
                    "rule c",
                    f"{key} is remembered as {remembered!r}, which is not a prefix of "
                    f"{spoken.text!r}",
                    (spoken.born["seq"], event["seq"]),
                )
            )
        if spoken.call is not None:
            order.append((entries[0][0], spoken.born["seq"], key))
    order.sort()
    last_born = -1
    for _index, born, key in order:
        if born < last_born:
            context.findings.append(
                Finding(
                    "rule c",
                    f"{key} appears out of order in assistant messages",
                    (born, event["seq"]),
                )
            )
            break
        last_born = born


def _after_its_turns(
    context: _Context, index: int, what: str, source: Event, shown: _Context, why: str
) -> None:
    """Rule e: the item at ``index`` comes after each user turn the model was ``shown``."""
    for _item, speech_index in shown.holds.speeches:
        ended = context.holds.last_item_of(speech_index)
        if ended is not None and index < ended:
            context.findings.append(
                Finding(
                    "rule e",
                    f"{what} appears before speech {speech_index}, {why}",
                    (source["seq"], context.event["seq"]),
                )
            )


def _causal_order(view: View, context: _Context, by_request: dict[int, _Context]) -> None:
    """Rule e: a reply and a tool item come after the user turns the model answered from."""
    by_key = view.spoken_by_key
    for key, entries in context.holds.said.items():
        spoken = by_key.get(key)
        if spoken is None or spoken.call is None:
            continue
        source = view.calls[spoken.call].request
        shown = by_request[source["seq"]]
        _after_its_turns(
            context,
            entries[0][0],
            f"the reply of call {spoken.call}",
            source,
            shown,
            "which it was generated from",
        )
    for index, item in enumerate(context.items):
        if item["type"] not in _TOOL_ITEMS:
            continue
        call_id = item["call_id"]
        asked = view.request_of.get(call_id)
        if asked is None or asked.request["seq"] >= context.event["seq"]:
            continue  # no call the model had made: rule f
        what = f"item {index}, the {_TOOL_ITEMS[item['type']]} of "
        what += f"{view.asked[call_id]['name']} ({call_id!r})"
        shown = by_request[asked.request["seq"]]
        _after_its_turns(
            context, index, what, asked.request, shown, "which the model was shown when it asked"
        )


def _played_before(view: View, context: _Context) -> None:
    """Rule e: what finished playing before a user turn began comes before that turn."""
    if view.origin is None:
        return  # no true start for any speech
    by_index = {s.index: s for s in view.speeches}
    for key, entries in context.holds.said.items():
        playout = view.playouts.get(key)
        if playout is None:
            continue
        done = playout.settled
        if done is None or playout.unknown:
            continue
        index = entries[0][0]
        for speech_item, speech_index in context.holds.speeches:
            speech = by_index[speech_index]
            gap = speech.segment_start - done["t_us"]
            if gap <= 0:
                continue
            if speech_item < index:
                context.used += [done, speech.delivery]
                context.findings.append(
                    Finding(
                        "rule e",
                        f"{key} appears after speech {speech.index}, which began {gap} us "
                        "after it finished playing",
                        (done["seq"], speech.delivery["seq"], context.event["seq"]),
                    )
                )


def check(view: View, policy: policies.M2) -> ContractResult:
    contexts = []
    for shown in view.contexts:
        delivered = [s for s in view.delivered if s.delivery["seq"] < shown.event["seq"]]
        delivered, fresh = _fresh_handoff(view, shown, delivered)
        context = _Context(
            shown.label, shown.event, shown.items, delivered, shown.holds, used=[shown.event]
        )
        if fresh:
            context.unknown.append(
                (
                    "handoff-context",
                    (
                        "the receiving agent supplied its own "
                        "context; earlier conversation cannot be attributed"
                    ),
                )
            )
        contexts.append(context)
    by_request = {c.event["seq"]: c for c in contexts}

    verdicts = []
    for context in contexts:
        _user_text(view, context)
        _no_loss(view, policy, context)
        _replies(view, context)
        stand_ins = m2_tools.tool_calls(view, context, by_request)
        refused = m2_tools.unrun_results(view, context)
        _causal_order(view, context, by_request)
        _played_before(view, context)
        m2_tools.as_asked(view, context)
        verdicts.append(
            verdict(
                "M2",
                {"context": context.label},
                f"{context.label} does not show the conversation that happened"
                if context.findings
                else f"cannot tell whether {context.label} shows the conversation that happened"
                if context.unknown
                else f"{context.label} shows the conversation that happened",
                events=context.used,
                findings=context.findings,
                missing=context.unknown,
                measures={
                    "user_turns": len(context.present),
                    "said_matched": len(context.holds.said),
                    "stand_in_results": stand_ins,
                    "refused_calls": refused,
                },
            )
        )
    return result("M2", policy, verdicts)
