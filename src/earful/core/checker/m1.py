"""M1. Played vs. remembered: what the agent remembers having said matches what was played."""

from __future__ import annotations

from typing import Any

from . import policy as policies
from .records import plain
from .report import ContractResult, Finding, Verdict, result, verdict
from .view import Playout, Shown, Spoken, View
from .wording import has_spoken_stems, map_remembered_words, spoken_words_of, surface_forms


def _window_evicted(view: View, item: Spoken, context: Shown) -> bool:
    """Whether ``item`` was born before the oldest retained turn of a declared sliding window."""
    if view.context_policy.window != "sliding" or context.call is None:
        return False
    retained_seqs: list[int] = []
    by_index = {s.index: s for s in view.speeches}
    for _idx, speech_index in context.holds.speeches:
        speech = by_index.get(speech_index)
        if speech is not None and speech.final is not None:
            retained_seqs.append(speech.final["seq"])
    for key in context.holds.said:
        spoken = view.spoken_by_key.get(key)
        if spoken is not None:
            retained_seqs.append(spoken.born["seq"])
    if not retained_seqs:
        return False
    return item.born["seq"] < min(retained_seqs)


def _judged_in(view: View, item: Spoken, playout: Playout) -> tuple[list[Shown], list[str]]:
    """The commit points and contexts that must agree with what was played of ``item``."""
    calls = [c for c in view.contexts if c.call is not None]
    history = [c for c in view.contexts if c.call is None]
    commits = [c for c in view.committed if item.key in c.holds.said]
    if playout.settled is None:
        after = item.born["seq"]
        flags = ["never_reached_the_output", "judged_on_final_history"]
        selected_commits = [c for c in commits if c.event["seq"] > after]
        return selected_commits + [c for c in calls if c.event["seq"] > after] + history, flags
    after = playout.settled["seq"]
    selected_commits = [c for c in commits if c.event["seq"] > after]
    following = [c for c in calls if c.event["seq"] > after]
    hist = [c for c in history if c.event["seq"] > after]
    if following:
        item_agent = view.agent_of(item.born)
        if (
            item_agent is not None
            and hist
            and any(view.agent_of(c.event) not in (None, item_agent) for c in following)
            and not any(view.agent_of(c.event) == item_agent for c in following)
        ):
            return selected_commits + following + hist, ["judged_on_final_history"]
        return selected_commits + following, []
    if hist:
        return selected_commits + hist, ["judged_on_final_history"]
    return selected_commits, []


def _compare(
    view: View,
    policy: policies.M1,
    item: Spoken,
    playout: Playout,
    text: str | None,
    marked: bool | None,
    context: Shown,
) -> tuple[dict[str, Any], list[Finding], list[tuple[str, str]]]:
    words = spoken_words_of(item)
    played, cut = playout.played, playout.cut
    cp = view.context_policy
    forms = surface_forms(item, cp)
    cut_short = played < len(words) or playout.interrupted
    label = context.label
    findings: list[Finding] = []
    missing: list[tuple[str, str]] = []
    seqs = (context.event["seq"],)
    prefix_ok = text is None or any(plain(f).startswith(plain(text)) for f in forms)
    obscured = False
    if text is not None and prefix_ok:
        whole, partly, obscured = map_remembered_words(item, words, text, cp, cut_short=cut_short)
    else:
        whole, partly = (0, 0)
    remembered = whole + partly
    if remembered > played + cut:
        drift = view.end_us(item, remembered) - view.end_us(item, played + cut)
    elif whole < played:
        drift = view.end_us(item, whole) - view.end_us(item, played)
    else:
        drift = 0
    row = {
        "context": label,
        "remembered": remembered,
        "drift_us": drift,
        "remembered_minus_played": remembered - played,
        "remembered_minus_played_and_cut": remembered - played - cut,
        "marked_interrupted": marked,
    }
    if not prefix_ok:
        expected = forms[-1]
        findings.append(
            Finding(
                "rule 1",
                f"{label}: what it holds ({text!r}) is not a prefix of what was spoken "
                f"({expected!r})",
                seqs,
            )
        )
        return row, findings, missing
    if playout.first_audible_us is None:
        if text is not None and plain(text) and has_spoken_stems(item.text):
            findings.append(
                Finding(
                    "rule 4",
                    f"{label}: it never became audible, yet {remembered} "
                    "word(s) of it are remembered",
                    seqs,
                )
            )
        return row, findings, missing
    if obscured:
        missing.append(
            (
                "redacted-reply",
                (
                    f"{label}: declared redaction erased all distinguishing words of an "
                    "interrupted reply, so how much of it is remembered cannot be told"
                ),
            )
        )
        return row, findings, missing
    if not cut_short and text is None:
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
    return row, findings, missing


def _fresh_handoff(view: View, item: Spoken, context: Shown) -> bool:
    """Whether ``context`` started fresh after a handoff or agent switch."""
    between = [
        outcome
        for outcome in view.handoffs
        if item.born["seq"] < outcome["seq"] < context.event["seq"]
    ]
    cutoff = between[-1]["seq"] if between else item.born["seq"]
    delivered_before = {s.index for s in view.delivered if s.delivery["seq"] < cutoff}
    return bool(delivered_before) and not (delivered_before & context.holds.present)


def _check_realtime_truncations(view: View, policy: policies.M1) -> list[Verdict]:
    """Compare ``realtime.truncated.audio_end_ms`` against sink-played microseconds."""
    truncs = [e for e in view.events if e["kind"] == "realtime.truncated"]
    if not truncs:
        return []
    by_call: dict[int, list[int]] = {}
    for u in view.utterances.values():
        if u.call is not None:
            by_call.setdefault(u.call, []).append(u.utterance)
    heard_segs = view.heard_segments()

    out: list[Verdict] = []
    for e in truncs:
        d = e["data"]
        if d["utterance"] is None and d["call"] is None:
            continue
        utt_nums: set[int] = set()
        if d["utterance"] is not None:
            utt_nums.add(d["utterance"])
        elif d["call"] is not None:
            utt_nums.update(by_call.get(d["call"], ()))
        matched = [seg for seg in heard_segs if any(u in utt_nums for u in seg.utterances)]
        has_open = any(
            seg.finished is None
            and seg.started is not None
            and seg.started["data"]["utterance"] in utt_nums
            for seg in view.segments.values()
        ) or (not matched and bool(view.open_segments()))
        if has_open:
            out.append(
                verdict(
                    "M1",
                    {"realtime_item": d["item_id"], "utterance": d["utterance"]},
                    "cannot tell how much of it was played",
                    events=[e, *(seg.event for seg in matched)],
                    missing=[("run-ended", "the run ended before its playout finished")],
                )
            )
            continue
        played_us = sum(view.segment_played_us_for(seg, utt_nums) for seg in matched)
        truncated_us = int(d["audio_end_ms"]) * 1000
        findings: list[Finding] = []
        if truncated_us > played_us + policy.ahead_us:
            over = truncated_us - played_us
            findings.append(
                Finding(
                    "rule 3",
                    f"realtime truncate {d['audio_end_ms']} ms is {over} us ahead of "
                    f"sink playout ({played_us} us; ahead_us={policy.ahead_us})",
                    (e["seq"], *(seg.event["seq"] for seg in matched)),
                )
            )
        elif truncated_us + policy.behind_us < played_us:
            short = played_us - truncated_us
            findings.append(
                Finding(
                    "rule 2",
                    f"realtime truncate {d['audio_end_ms']} ms is {short} us behind "
                    f"sink playout ({played_us} us; behind_us={policy.behind_us})",
                    (e["seq"], *(seg.event["seq"] for seg in matched)),
                )
            )
        out.append(
            verdict(
                "M1",
                {"realtime_item": d["item_id"], "utterance": d["utterance"]},
                f"truncated at {d['audio_end_ms']} ms vs sink played {played_us / 1000:.1f} ms",
                events=[e, *(seg.event for seg in matched)],
                findings=findings,
                measures={
                    "audio_end_us": truncated_us,
                    "sink_played_us": played_us,
                    "delta_us": truncated_us - played_us,
                },
            )
        )
    return out


def check(view: View, policy: policies.M1) -> ContractResult:
    verdicts = []
    cp = view.context_policy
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
        spoken_words = spoken_words_of(item)
        if view.stopped_as_it_ended(playout, len(spoken_words)):
            flags.append("stopped_as_it_ended")
        if playout.outlasted_hangup:
            flags.append("played_on_after_the_hangup")
            base.append(view.hangup)
        findings, rows = [], []
        unknown: list[tuple[str, str]] = []
        for context in contexts:
            held = context.holds
            text: str | None = None
            marked: bool | None = None
            if item.key in held.said:
                first_idx = held.first(item.key)
                if first_idx is not None and context.items[first_idx].get("context_op"):
                    continue
                text = held.remembered(item.key)
                marked = bool(context.items[first_idx or 0].get("interrupted"))
            if text is None and _window_evicted(view, item, context):
                continue
            if text is None and played:
                item_agent = view.agent_of(item.born)
                ctx_agent = (
                    view.agent_of(context.event) if context.event["kind"] == "llm.request" else None
                )
                cross_agent = (
                    item_agent is not None and ctx_agent is not None and item_agent != ctx_agent
                )
                has_handoff = any(
                    item.born["seq"] < o["seq"] < context.event["seq"] for o in view.handoffs
                )
                if cross_agent or has_handoff:
                    if _fresh_handoff(view, item, context):
                        if cp.handoff == "fresh_allowed":
                            continue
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
                    if cross_agent:
                        continue
            if (
                text is None
                and context.event["kind"] in ("llm.request", "history.final")
                and context.holds.unsaid
            ):
                forms = surface_forms(item, cp)
                cut_short = played < len(spoken_words) or playout.interrupted
                marked_match = next(
                    (
                        context.items[i]
                        for i in context.holds.unsaid
                        if context.items[i].get("context_op")
                        and context.items[i].get("text")
                        and any(
                            plain(f).startswith(plain(context.items[i].get("text") or ""))
                            if cut_short
                            else plain(context.items[i].get("text") or "") == plain(f)
                            for f in forms
                        )
                    ),
                    None,
                )
                if marked_match is not None:
                    text = marked_match.get("text")
                    marked = bool(marked_match.get("interrupted"))
                else:
                    marked_summary = any(
                        context.items[i].get("context_op")
                        and plain(context.items[i].get("text") or "")
                        and not any(
                            plain(f).startswith(plain(context.items[i].get("text") or ""))
                            for f in forms
                        )
                        for i in context.holds.unsaid
                    )
                    if marked_summary:
                        continue
                    if not cp.allow_synthetic_turns:
                        unmarked = [
                            i
                            for i in context.holds.unsaid
                            if not context.items[i].get("context_op")
                            and context.items[i].get("text")
                        ]
                        if unmarked:
                            unknown.append(
                                (
                                    "undeclared-context-transform",
                                    (
                                        f"{context.label}: uncorrelated assistant message(s) "
                                        f"{unmarked} prevent checking whether this spoken reply "
                                        "was preserved; mark intentional replacements with "
                                        "earful.mark_context()"
                                    ),
                                )
                            )
                            continue
            row, found, lost = _compare(view, policy, item, playout, text, marked, context)
            if lost:
                unknown.extend(lost)
                continue
            rows.append(row)
            findings += found

        pauses = sum(len(seg.gaps()) for seg in playout.segments)
        measures = {
            "words": len(spoken_words),
            "played": played,
            "cut": cut,
            "pauses": pauses,
            "contexts": rows,
        }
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
                f"{played} of {len(spoken_words)} words played"
                + (", one cut" if cut else "")
                + (f"; remembered {rows[0]['remembered']}" if rows else ""),
                events=events,
                findings=findings,
                missing=unknown,
                measures=measures,
                flags=flags,
            )
        )
    verdicts.extend(_check_realtime_truncations(view, policy))
    return result("M1", policy, verdicts)
