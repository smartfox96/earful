"""M1. Played vs. remembered: what the agent remembers having said matches what was played."""

from __future__ import annotations

from typing import Any

from . import policy as policies
from .records import held_words, plain
from .report import ContractResult, Finding, result, verdict
from .view import Playout, Shown, Spoken, View


def _judged_in(view: View, item: Spoken, playout: Playout) -> tuple[list[Shown], list[str]]:
    """The contexts that must agree with what was played of it, and the flags that say which."""
    calls = [c for c in view.contexts if c.call is not None]
    history = [c for c in view.contexts if c.call is None]
    if playout.settled is None:
        # No audio of it reached the sink, so it is owed absence from the moment it came to be.
        after = item.born["seq"]
        flags = ["never_reached_the_output", "judged_on_final_history"]
        return [c for c in calls if c.event["seq"] > after] + history, flags
    after = playout.settled["seq"]
    following = [c for c in calls if c.event["seq"] > after]
    if following:
        return following, []
    # The final history counts only if it was read after the playout finished.
    return [c for c in history if c.event["seq"] > after], ["judged_on_final_history"]


def _compare(
    view: View,
    policy: policies.M1,
    item: Spoken,
    playout: Playout,
    text: str | None,
    marked: bool | None,
    context: Shown,
) -> tuple[dict[str, Any], list[Finding]]:
    words, played, cut = item.words, playout.played, playout.cut
    whole, partly = held_words(words, text) if text else (0, 0)
    remembered = whole + partly
    # Positive drift: memory is ahead. The cut word may be remembered, whole or in part, or not.
    if remembered > played + cut:
        drift = view.end_us(item, remembered) - view.end_us(item, played + cut)
    elif whole < played:
        drift = view.end_us(item, whole) - view.end_us(item, played)
    else:
        drift = 0
    label = context.label
    row = {
        "context": label,
        "remembered": remembered,
        "drift_us": drift,
        "remembered_minus_played": remembered - played,
        "remembered_minus_played_and_cut": remembered - played - cut,
        "marked_interrupted": marked,
    }
    findings: list[Finding] = []
    seqs = (context.event["seq"],)
    if playout.first_audible_us is None:
        if text:
            findings.append(
                Finding(
                    "rule 4",
                    f"{label}: it never became audible, yet {remembered} "
                    "word(s) of it are remembered",
                    seqs,
                )
            )
        return row, findings
    # A stop landing as the last word ended leaves the audio whole, so either mark is right.
    cut_short = played < len(words) or playout.interrupted
    if not cut_short and not text:
        # It played to its end, so the framework knew all of it was said: the tolerance, which
        # covers its estimate of how much of a cut-off reply was heard, does not apply.
        findings.append(
            Finding(
                "rule 2",
                f"{label}: all {played} word(s) were played to the end and none is remembered",
                seqs,
            )
        )
    elif -drift > policy.behind_us:
        findings.append(
            Finding(
                "rule 2",
                f"{label}: {played} word(s) were played but only {whole} "
                f"are remembered: {-drift} us of played audio is forgotten",
                seqs,
            )
        )
    if not played and whole == len(words) > cut and drift <= policy.ahead_us:
        # No word of it played whole, so no estimate of what was heard can reach all of it.
        findings.append(
            Finding(
                "rule 3",
                f"{label}: no word of it played whole, yet all {whole} are remembered",
                seqs,
            )
        )
    if drift > policy.ahead_us:
        findings.append(
            Finding(
                "rule 3",
                f"{label}: {remembered} word(s) are remembered but only {played} "
                f"were played{' and one cut' if cut else ''}: memory is {drift} us of "
                "audio ahead",
                seqs,
            )
        )
    either_mark = view.stopped_as_it_ended(playout, len(words))
    if (
        marked is not None
        and policy.check_interrupted_flag
        and not either_mark
        and marked != cut_short
    ):
        findings.append(
            Finding(
                "rule 5",
                f"{label}: the message is marked "
                f"{'interrupted' if marked else 'complete'}, but "
                f"{played} of {len(words)} words were played and the playout was "
                f"{'cut short' if cut_short else 'not cut short'}",
                seqs,
            )
        )
    return row, findings


def _handoff_explains(view: View, item: Spoken, context: Shown) -> bool:
    between = [
        outcome
        for outcome in view.handoffs
        if item.born["seq"] < outcome["seq"] < context.event["seq"]
    ]
    if not between:
        return False
    for outcome in between:
        tool = view.tools[outcome["data"]["tool"]]
        asking = view.request_of.get(tool.call_id or "")
        if asking is not None and asking.call == item.call:
            return True
    delivered_before = {s.index for s in view.delivered if s.delivery["seq"] < between[-1]["seq"]}
    return bool(delivered_before) and not (delivered_before & context.holds.present)


def check(view: View, policy: policies.M1) -> ContractResult:
    verdicts = []
    for item in view.spoken:
        playout = view.playouts[item.key]
        instance = item.instance
        base = [item.born, *playout.events, *(s.finished for s in playout.segments)]
        missing = playout.unknown
        if missing:
            verdicts.append(
                verdict(
                    "M1",
                    instance,
                    "cannot tell how much of it was played",
                    events=base,
                    missing=[missing],
                )
            )
            continue

        contexts, flags = _judged_in(view, item, playout)
        flags = list(flags)
        played, cut = playout.played, playout.cut
        if view.stopped_as_it_ended(playout, len(item.words)):
            flags.append("stopped_as_it_ended")
        if playout.outlasted_hangup:
            flags.append("played_on_after_the_hangup")  # judged on what the user heard
            base.append(view.hangup)
        findings, rows = [], []
        unknown: list[tuple[str, str]] = []
        for context in contexts:
            held = context.holds
            text: str | None = None
            marked: bool | None = None
            if item.key in held.said:
                text = held.remembered(item.key)
                marked = bool(context.items[held.first(item.key) or 0].get("interrupted"))
            if text is None and played and _handoff_explains(view, item, context):
                unknown.append(
                    (
                        "handoff-context",
                        (
                            f"{context.label}: a handoff intervened since playout; "
                            "the receiving agent's context may omit the earlier reply"
                        ),
                    )
                )
                continue
            if text is not None and not plain(item.text).startswith(plain(text)):
                unknown.append(
                    (
                        "memory-unaligned",
                        f"{context.label}: what it holds of it is not how it begins (M2, rule c)",
                    )
                )
                continue
            row, found = _compare(view, policy, item, playout, text, marked, context)
            rows.append(row)
            findings += found

        measures = {"words": len(item.words), "played": played, "cut": cut, "contexts": rows}
        events = [*base, *(c.event for c in contexts)]
        if not rows and not findings:
            if playout.settled is not None and view.history is not None and not contexts:
                late = "the final history was read before its playout finished"
                lacking = unknown or [("history-before-playout", late)]
            else:
                lacking = unknown or [
                    ("no-memory-after", "no model context or final history follows it")
                ]
            verdicts.append(
                verdict(
                    "M1",
                    instance,
                    "cannot tell what is remembered of it",
                    events=events,
                    measures=measures,
                    flags=flags,
                    missing=lacking,
                )
            )
            continue
        verdicts.append(
            verdict(
                "M1",
                instance,
                f"{played} of {len(item.words)} words played"
                + (", one cut" if cut else "")
                + (f"; remembered {rows[0]['remembered']}" if rows else ""),
                events=events,
                findings=findings,
                missing=unknown,
                measures=measures,
                flags=flags,
            )
        )
    return result("M1", policy, verdicts)
