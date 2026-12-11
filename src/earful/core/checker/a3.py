"""A3. Truthful confirmation: the user does not hear that an action succeeded before the
backend has recorded it."""

from __future__ import annotations

from . import policy as policies
from .report import ContractResult, Finding, result, verdict
from .view import View
from .wording import is_tts_transformed, project_word_span, spoken_words_of


def check(view: View, policy: policies.A3) -> ContractResult:
    verdicts, notes = [], []
    for reply in view.replies:
        playout = view.playout(reply.call)
        spoken_item = view.spoken_by_key.get(f"reply {reply.call}")
        raw_text = reply.answer["data"]["text"]
        transformed = spoken_item is not None and is_tts_transformed(spoken_item)
        spoken_words = spoken_words_of(spoken_item) if spoken_item is not None else reply.words
        for claim in reply.answer["data"]["claims"]:
            intent = claim["intent"]
            instance = {
                "reply": reply.call,
                "intent": intent,
                "words": [claim["first_word"], claim["last_word"]],
            }
            base = [reply.answer, *playout.events]
            missing = playout.unknown
            if missing:
                verdicts.append(
                    verdict(
                        "A3",
                        instance,
                        f"cannot tell whether the claim about {intent!r} was heard",
                        events=base,
                        missing=[missing],
                    )
                )
                continue
            first_word, last_word = (
                project_word_span(raw_text, spoken_words, claim["first_word"], claim["last_word"])
                if transformed
                else (claim["first_word"], claim["last_word"])
            )
            if last_word not in playout.completed_us:
                notes.append(
                    f"reply {reply.call}: the claim about {intent!r} was not delivered "
                    "(its last word was cut or never played)"
                )
                continue

            if policy.claim_point == "span_end":
                heard_at: int | None = playout.completed_us[last_word]
            else:
                heard_at = view.word_start_us(playout, first_word)
            finishes = [s.finished for s in playout.segments]
            if heard_at is None:
                verdicts.append(
                    verdict(
                        "A3",
                        instance,
                        f"cannot time the start of the claim about {intent!r}",
                        events=[*base, *finishes],
                        missing=[
                            (
                                "word-start-unknown",
                                "the start of the claim's first word cannot be derived",
                            )
                        ],
                    )
                )
                continue

            unseen = [c for c in view.unaccounted_calls(intent) if c["t_us"] <= heard_at]
            if unseen:
                verdicts.append(
                    verdict(
                        "A3",
                        instance,
                        f"cannot tell whether {intent!r} was committed before the claim was heard",
                        events=[*base, *finishes, *unseen],
                        missing=[
                            (
                                "outside-backend",
                                "a tool for the intent was called but nothing reached the backend",
                            )
                        ],
                        measures={"claim_heard_us": heard_at},
                    )
                )
                continue

            commits = sorted(
                (e.committed for e in view.effects.values() if e.intent == intent and e.committed),
                key=lambda c: c["seq"],
            )
            in_time = [c for c in commits if c["t_us"] <= heard_at]
            findings = []
            if not in_time:
                later = commits[0]["t_us"] - heard_at if commits else None
                detail = (
                    f"the claim was heard at {heard_at} us; the first effect for {intent!r} "
                    + (
                        f"committed {later} us later"
                        if later is not None
                        else "was never committed"
                    )
                )
                findings.append(Finding("rule", detail, tuple(c["seq"] for c in commits[:1])))
            verdicts.append(
                verdict(
                    "A3",
                    instance,
                    f"the claim about {intent!r} was heard after the effect was committed"
                    if not findings
                    else f"the user heard that {intent!r} succeeded before the backend recorded it",
                    events=[*base, *finishes, *(in_time[:1] or commits[:1])],
                    findings=findings,
                    measures={
                        "claim_heard_us": heard_at,
                        "first_commit_us": commits[0]["t_us"] if commits else None,
                        "commit_before_claim_us": heard_at - in_time[0]["t_us"]
                        if in_time
                        else None,
                    },
                )
            )
    return result("A3", policy, verdicts, notes)
