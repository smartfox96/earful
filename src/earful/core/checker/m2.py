"""M2. Turn integrity: each model call is shown the conversation that happened, in order,
governed by the declared ``ContextPolicy``."""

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
    window_cutoff_seq: int | None = None

    @property
    def present(self) -> set[int]:
        return self.holds.present

    def places(self, kind: str, call_id: str) -> list[int]:
        return [
            index
            for index, item in enumerate(self.items)
            if item["type"] == kind and item["call_id"] == call_id
        ]


def _fresh_handoff(
    view: View, shown: Shown, delivered: list[Speech]
) -> tuple[list[Speech], bool, int | None]:
    """If a receiving agent started a fresh context after a handoff, scope delivered turns."""
    if not view.handoffs or not delivered:
        return delivered, False, None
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
            return later, True, int(boundary["seq"])
    return delivered, False, None


def _system_injections(view: View, context: _Context) -> None:
    """Allow system/developer messages by default; flag undeclared injections when disabled."""
    if view.context_policy.allow_system_injections:
        return
    for index, item in enumerate(context.items):
        if item["type"] != "message" or item.get("role") not in ("system", "developer"):
            continue
        if index == 0 or item.get("context_op"):
            continue  # initial instructions or explicitly marked context op
        context.unknown.append(
            (
                "undeclared-context-transform",
                (
                    f"item {index} is a {item.get('role')} message while "
                    "ContextPolicy(allow_system_injections=False); set "
                    "allow_system_injections=True or mark it with earful.mark_context()"
                ),
            )
        )


def _user_text(view: View, context: _Context) -> None:
    """Rule a: correlated user items match delivered transcripts (modulo redact_patterns);
    uncorrelated user items require ``allow_synthetic_turns`` or ``context_op``."""
    cp = view.context_policy
    by_index = {s.index: s for s in view.speeches}
    present_texts = {plain(by_index[s].transcript) for s in context.present}
    present_texts.discard("")
    for index in context.holds.stray:
        item = context.items[index]
        if item.get("context_op") or cp.allow_synthetic_turns:
            continue
        text = item.get("text")
        if plain(text) in present_texts:
            context.findings.append(
                Finding(
                    "rule a",
                    f"item {index} repeats a delivered user turn: {text!r}",
                    (context.event["seq"],),
                )
            )
            continue
        context.unknown.append(
            (
                "undeclared-context-transform",
                (
                    f"item {index} is an uncorrelated user message ({text!r}); set "
                    "ContextPolicy(allow_synthetic_turns=True) or mark it with "
                    "earful.mark_context() if intentional"
                ),
            )
        )
    seen: list[int] = []
    for index, item in enumerate(context.items):
        if item["type"] != "message" or item.get("role") != "user":
            continue
        speeches = item.get("speeches", [])
        if not speeches:
            continue
        if not item.get("context_op"):
            raw_expected = " ".join(by_index[s].transcript for s in speeches)
            expected = plain(raw_expected)
            got = plain(item.get("text"))
            ok = got == expected
            if not ok and cp.redact_patterns:
                ok = got == plain(cp.redact(raw_expected))
            if not ok:
                context.findings.append(
                    Finding(
                        "rule a",
                        f"item {index} holds {got!r}, but its speeches {speeches} said "
                        f"{expected!r}",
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


def _stray_covers_speech(view: View, context: _Context, speech: Speech) -> bool:
    """Whether an eligible uncorrelated user item matches ``speech``'s exact turn text.
    Unattributed synthetic turns under ``allow_synthetic_turns=True`` never mask a missing
    delivered speech."""
    if not context.holds.stray:
        return False
    cp = view.context_policy
    eligible = [
        idx
        for idx in context.holds.stray
        if context.items[idx].get("context_op") is not None or not cp.allow_synthetic_turns
    ]
    if not eligible:
        return False
    candidates = {plain(speech.transcript)}
    if cp.redact_patterns:
        candidates.add(plain(cp.redact(speech.transcript)))
    delivered = [s for s in context.delivered if not s.backchannel and s.words]
    pos = next((i for i, s in enumerate(delivered) if s.index == speech.index), None)
    if pos is not None:
        for start in range(pos + 1):
            for end in range(pos, len(delivered)):
                if start == pos and end == pos:
                    continue
                joined = " ".join(s.transcript for s in delivered[start : end + 1])
                candidates.add(plain(joined))
                if cp.redact_patterns:
                    candidates.add(plain(cp.redact(joined)))
    candidates.discard("")
    if not candidates:
        return False
    for idx in eligible:
        text = plain(context.items[idx].get("text"))
        if text in candidates:
            return True
    return False


def _no_loss(
    view: View,
    policy: policies.M2,
    context: _Context,
    prev_cutoff: int | None,
) -> int | None:
    """Rule b: delivered transcripts are conserved (or evicted monotonically under a sliding
    window keeping at least ``min_kept_turns``)."""
    cp = view.context_policy
    event = context.event
    owed = [
        s
        for s in context.delivered
        if not s.backchannel
        and s.words
        and event["t_us"] - view.turn_over_us(s) > policy.user_commit_lag_us
    ]
    if not owed:
        return prev_cutoff

    if cp.window == "sliding" and context.event["kind"] == "llm.request":
        present_all = [
            s
            for s in context.delivered
            if not s.backchannel and s.words and s.index in context.present
        ]
        all_turns = [s for s in context.delivered if not s.backchannel and s.words]
        need = min(len(all_turns), cp.min_kept_turns)
        if not present_all:
            # Check whether all owed turns were wholesale lineage-stripped into stray items.
            uncovered = [s for s in owed if not _stray_covers_speech(view, context, s)]
            if uncovered and need > 0:
                speech = uncovered[-1]
                context.used.append(speech.delivery)
                late = event["t_us"] - view.turn_over_us(speech)
                context.findings.append(
                    Finding(
                        "rule b",
                        f"the turn of speech {speech.index} was over {late} us before "
                        "this context, which retains fewer than "
                        f"min_kept_turns={cp.min_kept_turns} user turn(s)",
                        (speech.delivery["seq"], event["seq"]),
                    )
                )
            return prev_cutoff
        earliest = present_all[0]
        if prev_cutoff is not None and earliest.index < prev_cutoff:
            context.findings.append(
                Finding(
                    "rule b",
                    f"sliding window moved backwards from speech {prev_cutoff} to "
                    f"speech {earliest.index}",
                    (earliest.delivery["seq"], event["seq"]),
                )
            )
        suffix = [s for s in owed if s.index >= earliest.index]
        if len(present_all) < need:
            context.findings.append(
                Finding(
                    "rule b",
                    f"sliding window kept {len(present_all)} turn(s), fewer than "
                    f"min_kept_turns={cp.min_kept_turns}",
                    (event["seq"],),
                )
            )
        for speech in suffix:
            if speech.index in context.present or _stray_covers_speech(view, context, speech):
                continue
            context.used.append(speech.delivery)
            late = event["t_us"] - view.turn_over_us(speech)
            context.findings.append(
                Finding(
                    "rule b",
                    f"the turn of speech {speech.index} was over {late} us before "
                    "this context and fell inside the kept sliding window, yet is missing",
                    (speech.delivery["seq"], event["seq"]),
                )
            )
        context.window_cutoff_seq = earliest.delivery["seq"]
        return max(prev_cutoff or 0, earliest.index)

    for speech in owed:
        if speech.index in context.present:
            continue
        if _stray_covers_speech(view, context, speech):
            continue
        context.used.append(speech.delivery)
        late = event["t_us"] - view.turn_over_us(speech)
        context.findings.append(
            Finding(
                "rule b",
                f"the turn of speech {speech.index} was over {late} us before "
                "this context, which does not hold its transcript",
                (speech.delivery["seq"], event["seq"]),
            )
        )
    return prev_cutoff


def _replies(view: View, context: _Context) -> None:
    """Rule c: correlated assistant messages are valid prefixes of scripted speech, in order;
    uncorrelated assistant messages require ``allow_synthetic_turns`` or ``context_op``."""
    cp = view.context_policy
    event = context.event
    for index in context.holds.unsaid:
        item = context.items[index]
        if item.get("context_op"):
            continue
        if item.get("parts"):
            context.findings.append(
                Finding(
                    "rule c",
                    f"item {index} holds assistant text outside its spoken parts: "
                    f"{item.get('text')!r}",
                    (event["seq"],),
                )
            )
        elif not cp.allow_synthetic_turns:
            context.unknown.append(
                (
                    "undeclared-context-transform",
                    (
                        f"item {index} is an uncorrelated assistant message "
                        f"({item.get('text')!r}); set "
                        "ContextPolicy(allow_synthetic_turns=True) or mark it with "
                        "earful.mark_context() if intentional"
                    ),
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
        first_idx = entries[0][0]
        if not context.items[first_idx].get("context_op"):
            remembered = context.holds.remembered(key)
            expected = cp.redact(spoken.text) if cp.redact_patterns else spoken.text
            if not plain(expected).startswith(plain(remembered)):
                context.findings.append(
                    Finding(
                        "rule c",
                        f"{key} is remembered as {remembered!r}, which is not a prefix of "
                        f"{expected!r}",
                        (spoken.born["seq"], event["seq"]),
                    )
                )
        if spoken.call is not None:
            order.append((first_idx, spoken.born["seq"], key))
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
            continue
        what = f"item {index}, the {_TOOL_ITEMS[item['type']]} of "
        what += f"{view.asked[call_id]['name']} ({call_id!r})"
        shown = by_request[asked.request["seq"]]
        _after_its_turns(
            context, index, what, asked.request, shown, "which the model was shown when it asked"
        )


def _played_before(view: View, context: _Context) -> None:
    """Rule e: what finished playing before a user turn began comes before that turn."""
    if view.origin is None:
        return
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
    cp = view.context_policy
    contexts = []
    for shown in view.contexts:
        delivered = [s for s in view.delivered if s.delivery["seq"] < shown.event["seq"]]
        delivered, fresh, handoff_seq = _fresh_handoff(view, shown, delivered)
        context = _Context(
            shown.label, shown.event, shown.items, delivered, shown.holds, used=[shown.event]
        )
        if fresh:
            if cp.handoff == "fresh_allowed":
                context.window_cutoff_seq = handoff_seq
            else:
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
    prev_cutoff: int | None = None
    for context in contexts:
        _system_injections(view, context)
        _user_text(view, context)
        prev_cutoff = _no_loss(view, policy, context, prev_cutoff)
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
