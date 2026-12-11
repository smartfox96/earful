"""Agreement tests for single-owner core rules across all consumers and boundary ties."""

from __future__ import annotations

import copy
import datetime
import decimal
import enum
import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from earful.core import (
    bundle,
    bundle_relation,
    crosscheck,
    html,
    ledger,
    metamorphic,
    schema,
    search,
)
from earful.core import (
    case as cases,
)
from earful.core.checker import FAIL, PASS, UNOBSERVABLE, check, m2_tools
from earful.core.checker.playing import audio_started_heard, clip_audible, word_heard
from earful.core.checker.records import map_redacted_words, redact_forms
from earful.core.checker.view import View
from earful.core.context_policy import ContextPolicy
from earful.core.predicate import Predicate
from earful.core.search import SearchSpace, faulted_versions
from earful.core.search.random_search import sample_random_candidates
from earful.core.search.space import anchors
from earful.core.temporal_trace import Trace, _match_value, sink_audible, word_played
from earful.core.unicode import has_transcript
from earful.scripted.parties.realtime import ScriptedRealtimeServer
from earful.scripted.parties.realtime_wire import openai_item_to_ledger
from earful.scripted.parties.stt import Recognition, transcripts
from earful.scripted.parties.user import Turn, UserSpeech, check_transcript
from earful.scripted.timing import WorldOrigin

GOLDEN_BARGE = (
    Path(__file__).resolve().parent
    / "golden"
    / "lk-1.9.1.barge_in_mid_word.ledger.normalized.jsonl"
)


def _seal(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run = ledger.run_id(events[0]["data"])
    return [{**e, "seq": i, "run": run} for i, e in enumerate(events)]


def _base_ledger() -> list[dict[str, Any]]:
    return copy.deepcopy(ledger.read_jsonl(GOLDEN_BARGE))


def _minimal_ledger(
    *,
    hangup_us: int | None = None,
    playout_start_us: int = 2_000_000,
    playout_end_us: int = 3_000_000,
    words_completed_us: list[int] | None = None,
    speech_start_us: int = 500_000,
    speech_end_us: int = 1_000_000,
    second_speech: dict[str, Any] | None = None,
    extra_events: list[dict[str, Any]] | None = None,
    mode: str = "plain",
    payload: dict[str, Any] | None = None,
    context_policy: dict[str, Any] | None = None,
    remembered_text: str | None = "Hello world today.",
    remembered_interrupted: bool = False,
) -> list[dict[str, Any]]:
    speeches: list[dict[str, Any]] = [
        {
            "speech": 0,
            "start_us": speech_start_us,
            "end_us": speech_end_us,
            "transcript": "Hi there.",
            "stt_delay_us": 100_000,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        }
    ]
    if second_speech is not None:
        speeches.append(second_speech)
    completed = words_completed_us or [2_300_000, 2_600_000, 3_000_000]
    header: dict[str, Any] = {
        "case": "agreement",
        "seed": 1,
        "clock": "virtual",
        "framework": {"name": "livekit-agents", "version": "1.9.1"},
        "witnesses": [
            "user",
            "voice",
            "model",
            "memory",
            "tools",
            "sink",
            "backend",
            "application",
        ],
        "contracts": {},
        "scenario": {
            "speeches": speeches,
            "hangup_us": hangup_us,
            "intents": [{"intent": "book", "tools": ["book"], "authorized": 1}],
            "delays": [],
            "faults": [],
            "session": {
                "min_interruption_duration_us": 500_000,
                "false_interruption_timeout_us": 2_000_000,
                "min_endpointing_delay_us": 500_000,
                "max_endpointing_delay_us": 3_000_000,
                "turn_detection": None,
                "extra_options": {},
                "allow_interruptions": True,
                "preemptive_generation": False,
            },
            "providers": {
                "vad": {"min_speech_us": 50_000, "min_silence_us": 200_000},
                "tts": {"ttfb_us": 100_000, "seconds_per_letter_us": 60_000},
                "sink": {"sample_rate": 24_000, "channels": 1, "can_pause": False},
                "backend": {"mode": mode, "default_latency_us": 50_000},
            },
            "witnessed_tools": ["book"],
            **({"context_policy": context_policy} if context_policy is not None else {}),
        },
    }
    events: list[dict[str, Any]] = [
        {
            "schema": ledger.SCHEMA,
            "source": "harness",
            "kind": "run.start",
            "t_us": 0,
            "data": header,
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.origin",
            "t_us": 0,
            "data": {"by": "microphone"},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.vad_start",
            "t_us": speech_start_us + 50_000,
            "data": {"speech": 0},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.transcript_final",
            "t_us": speech_end_us + 100_000,
            "data": {"speech": 0, "text": "Hi there."},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.vad_end",
            "t_us": speech_end_us + 200_000,
            "data": {"speech": 0},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "llm",
            "kind": "llm.request",
            "t_us": 1_700_000,
            "data": {
                "call": 1,
                "agent": "main",
                "handle": None,
                "step": None,
                "items": [
                    {
                        "type": "message",
                        "id": "m0",
                        "role": "user",
                        "text": "Hi there.",
                        "interrupted": False,
                        "speeches": [0],
                    }
                ],
            },
        },
        {
            "schema": ledger.SCHEMA,
            "source": "llm",
            "kind": "llm.response",
            "t_us": 1_800_000,
            "data": {
                "call": 1,
                "text": "Hello world today.",
                "tool_calls": [],
                "claims": [],
                "ttft_us": 50_000,
                "duration_us": 100_000,
            },
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "tts.synthesized",
            "t_us": 1_950_000,
            "data": {
                "utterance": 1,
                "call": 1,
                "part": 0,
                "handle": None,
                "text": "Hello world today.",
                "stamps": [1, 2, 3],
                "word_samples": [7200, 7200, 9600],
                "sample_rate": 24_000,
                "started_us": 1_850_000,
                "ttfb_us": 100_000,
            },
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.started",
            "t_us": playout_start_us,
            "data": {"segment": 1, "utterance": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.finished",
            "t_us": playout_end_us,
            "data": {
                "segment": 1,
                "utterances": [1],
                "words_played": [1, 2, 3][: len(completed)],
                "words_completed_us": completed,
                "word_cut": None,
                "word_cut_samples": 0,
                "text_played": " ".join(["Hello", "world", "today."][: len(completed)]),
                "pushed_us": playout_end_us - playout_start_us,
                "position_us": playout_end_us - playout_start_us,
                "interrupted": False,
                "audible": True,
            },
        },
    ]
    if payload is not None:
        events.extend(
            [
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.requested",
                    "t_us": 1_900_000,
                    "data": {
                        "request": 1,
                        "intent": "book",
                        "tool": None,
                        "key": "k1" if mode == "keyed" else None,
                        "payload": payload,
                        "latency_us": 50_000,
                    },
                },
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.committed",
                    "t_us": 1_950_000,
                    "data": {
                        "request": 1,
                        "intent": "book",
                        "key": "k1" if mode == "keyed" else None,
                        "receipt": "r1",
                        "count_for_intent": 1,
                    },
                },
            ]
        )
    if hangup_us is not None:
        events.append(
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "user.hangup",
                "t_us": hangup_us,
                "data": {},
            }
        )
    if extra_events:
        events.extend(extra_events)
    final_items: list[dict[str, Any]] = [
        {
            "type": "message",
            "id": "m0",
            "role": "user",
            "text": "Hi there.",
            "interrupted": False,
            "speeches": [0],
        }
    ]
    if remembered_text is not None:
        final_items.append(
            {
                "type": "message",
                "id": "m1",
                "role": "assistant",
                "text": remembered_text,
                "interrupted": remembered_interrupted,
                "parts": [{"call": 1, "utterance": None, "from": 0, "to": len(remembered_text)}],
            }
        )
    end_t = max(e["t_us"] for e in events) + 500_000
    events.extend(
        [
            {
                "schema": ledger.SCHEMA,
                "source": "harness",
                "kind": "history.final",
                "t_us": end_t,
                "data": {"read_from": "session", "items": final_items},
            },
            {
                "schema": ledger.SCHEMA,
                "source": "harness",
                "kind": "run.end",
                "t_us": end_t,
                "data": {
                    "stamp_errors": 0,
                    "executor_calls": 0,
                    "underruns": 0,
                    "harness_errors": [],
                    "framework_warnings": 0,
                },
            },
        ]
    )
    # Sort non-envelope events by time so hangup/extras sit in chronological order.
    body = sorted(events[1:-2], key=lambda e: e["t_us"])
    return _seal([events[0], *body, events[-2], events[-1]])


# ---------------------------------------------------------------------------
# 1. Redaction agreement (CK1, CK2, CK5, redacted-reply)
# ---------------------------------------------------------------------------


def test_redaction_agreement_raw_redacted_mapping_and_compaction():
    # CK1: declared redaction accepts raw OR redacted text in M1 rule 1 and M2 rule c.
    events_raw = _minimal_ledger(
        context_policy={"redact_patterns": [["world", "[REDACTED]"]]},
        remembered_text="Hello world today.",
    )
    rep_raw = check(events_raw)
    assert rep_raw.valid
    assert rep_raw.outcome("M1") == PASS
    assert rep_raw.outcome("M2") == PASS

    events_red = _minimal_ledger(
        context_policy={"redact_patterns": [["world", "[REDACTED]"]]},
        remembered_text="Hello [REDACTED] today.",
    )
    rep_red = check(events_red)
    assert rep_red.valid
    assert rep_red.outcome("M1") == PASS
    assert rep_red.outcome("M2") == PASS

    # CK2: multi-word redaction maps back to original word count (3 words -> 1 token).
    cp = ContextPolicy(redact_patterns=(("roasted squash soup", "[DISH]"),))
    words = ["Tonight", "we", "have", "a", "roasted", "squash", "soup", "to", "start"]
    assert redact_forms(" ".join(words), cp) == [
        " ".join(words),
        "Tonight we have a [DISH] to start",
    ]
    assert map_redacted_words(words, "Tonight we have a [DISH] to", cp, cut_short=True) == (
        8,
        0,
        False,
    )

    # Full reply redacted to empty string: uninterrupted passes, interrupted is unobservable.
    ev_unint = _minimal_ledger(
        context_policy={"redact_patterns": [["Hello world today\\.", ""]]},
        remembered_text="",
        remembered_interrupted=False,
    )
    rep_unint = check(ev_unint)
    assert rep_unint.valid and rep_unint.outcome("M1") == PASS

    ev_interrupted = _minimal_ledger(
        context_policy={"redact_patterns": [[".*", ""]]},
        words_completed_us=[2_300_000],
        remembered_text="",
        remembered_interrupted=True,
    )
    rep_int = check(ev_interrupted)
    assert rep_int.valid
    assert rep_int.outcome("M1") == UNOBSERVABLE
    assert "M1/redacted-reply" in rep_int.lost()

    # Wildcard replacement hiding every word of an interrupted reply is also redacted-reply.
    ev_wild = _minimal_ledger(
        context_policy={"redact_patterns": [[".+", "[HIDDEN]"]]},
        words_completed_us=[2_300_000],
        remembered_text="[HIDDEN]",
        remembered_interrupted=True,
    )
    rep_wild = check(ev_wild)
    assert rep_wild.valid
    assert rep_wild.outcome("M1") == UNOBSERVABLE
    assert "M1/redacted-reply" in rep_wild.lost()

    # CK5: redaction and compaction declared together accept a result that is both.
    view_both = View(
        _minimal_ledger(
            context_policy={
                "redact_patterns": [[r"\d{3}-\d{4}", "[PHONE]"]],
                "compact_tool_outputs": True,
            }
        )
    )
    expected = json.dumps({"phone": "555-1234", "extra": "dropped"})
    shown_both = {"output": json.dumps({"phone": "[PHONE]"})}
    assert m2_tools._tool_output_matches(view_both, shown_both, expected)
    assert m2_tools._tool_output_matches(view_both, {"output": expected}, expected)


# ---------------------------------------------------------------------------
# 2. Hangup & Heard view agreement across every reader (AL5, AL6, Sec. 5.2 1-2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hangup_us, expected_words, expected_audible",
    [
        (2_000_000, 0, False),  # audio starting exactly at hangup was NOT heard
        (2_299_999, 0, True),  # started before hangup, word 1 completes 1 us after
        (2_300_000, 1, True),  # word 1 completing exactly at hangup WAS heard
        (2_600_000, 2, True),  # word 2 completing exactly at hangup WAS heard
        (3_000_000, 3, True),  # all 3 words heard at hangup
    ],
)
def test_hangup_boundary_agreement_across_all_readers(
    hangup_us: int, expected_words: int, expected_audible: bool
):
    events = _minimal_ledger(
        hangup_us=hangup_us,
        playout_start_us=2_000_000,
        playout_end_us=3_000_000,
        words_completed_us=[2_300_000, 2_600_000, 3_000_000],
    )
    view = View(events)
    playout = view.playout(1)

    # Playing / View
    assert playout.played == expected_words
    assert (playout.first_audible_us is not None) == expected_audible
    assert bool(view.runs()) == expected_audible
    assert bool(view.heard_starts()) == expected_audible

    # HeardSegment, crosscheck.segments, metamorphic._spoken_segments
    segs = view.heard_segments()
    assert len(segs) == 1
    assert segs[0].played == expected_words
    assert segs[0].audible == expected_audible

    cc_segs = crosscheck.segments(events)
    assert cc_segs[0]["played"] == expected_words
    assert cc_segs[0]["audible"] == expected_audible

    from earful.core.metamorphic_oracles import _spoken_segments

    spoken_segs = _spoken_segments(events)
    expected_text = " ".join(["Hello", "world", "today."][:expected_words])
    assert spoken_segs == ([expected_text] if expected_audible and expected_text else [])

    # Temporal Trace: word completions and playout.started
    trace = Trace(events)
    word_events = [e for e in trace.events if e["kind"] == "__word_played__"]
    assert len(word_events) == expected_words
    assert bool(trace.matches(word_played())) == expected_audible
    # Nothing is audible at or after the hangup in Trace.
    for idx in trace.matches(sink_audible()):
        assert trace.times[idx] < hangup_us

    # HTML voice lane renders without error and marks post-hangup words as w-late.
    page = html.render(events)
    if expected_words < 3:
        assert "words after the hangup reached no one" in page
    else:
        assert "words after the hangup reached no one" not in page

    # Boundary helper predicates agree with every reader.
    assert audio_started_heard(2_000_000, hangup_us) == expected_audible
    assert (
        sum(word_heard(t, hangup_us) for t in (2_300_000, 2_600_000, 3_000_000)) == expected_words
    )
    assert bool(clip_audible([(2_000_000, 3_000_000)], hangup_us)) == expected_audible


def test_l1_hangup_at_deadline_boundary():
    # Speech 0 ends at 1.0 s, transcript at 1.1 s -> clock=1.1 s.
    # end_of_turn = 0.2 + 0.5 = 0.7 s; llm duration = 0.1 s; tts ttfb = 0.1 s; slack = 1.0 s.
    # Deadline = 1.1 + 0.7 + 0.1 + 0.1 + 1.0 = 3.0 s.
    deadline = 3_000_000

    # Audio starts exactly at deadline AND user hangs up at deadline -> ON TIME (PASS).
    ev_on_time = _minimal_ledger(
        hangup_us=deadline,
        playout_start_us=deadline,
        playout_end_us=deadline + 900_000,
        words_completed_us=[deadline + 300_000, deadline + 600_000, deadline + 900_000],
    )
    assert check(ev_on_time).outcome("L1") == PASS

    # Audio starts AFTER deadline and user hangs up AT deadline -> hangup does NOT excuse -> FAIL.
    ev_late = _minimal_ledger(
        hangup_us=deadline,
        playout_start_us=deadline + 100_000,
        playout_end_us=deadline + 900_000,
        words_completed_us=[deadline + 300_000, deadline + 600_000, deadline + 900_000],
    )
    assert check(ev_late).outcome("L1") == FAIL

    # Audio starts AFTER deadline and user hangs up 1 us BEFORE deadline -> excused (not_exercised).
    ev_left = _minimal_ledger(
        hangup_us=deadline - 1,
        playout_start_us=deadline + 100_000,
        playout_end_us=deadline + 900_000,
        words_completed_us=[deadline + 300_000, deadline + 600_000, deadline + 900_000],
    )
    assert check(ev_left).outcome("L1") == "not_exercised"


def test_l2_mid_speech_hangup_and_al5_cross_segment_stamp_replay():
    # AL6: user hangs up mid-speech before interruption point; audio continuing after hangup
    # must not fail L2.
    second = {
        "speech": 1,
        "start_us": 2_100_000,
        "end_us": 2_900_000,
        "transcript": "Stop now.",
        "stt_delay_us": 100_000,
        "expects_reply": False,
        "backchannel": False,
        "retires": [],
    }
    extras = [
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.vad_start",
            "t_us": 2_150_000,
            "data": {"speech": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.started",
            "t_us": 2_500_000,  # after hangup at 2.4 s -> must NOT trigger L2 rule b
            "data": {"segment": 2, "utterance": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.finished",
            "t_us": 2_900_000,
            "data": {
                "segment": 2,
                "utterances": [1],
                "words_played": [],
                "words_completed_us": [],
                "word_cut": None,
                "word_cut_samples": 0,
                "text_played": "",
                "pushed_us": 400_000,
                "position_us": 400_000,
                "interrupted": False,
                "audible": True,
            },
        },
    ]
    ev_hangup = _minimal_ledger(
        hangup_us=None,
        playout_start_us=2_000_000,
        playout_end_us=3_000_000,
        second_speech=second,
        extra_events=[
            *extras,
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "provider.fault_injected",
                "t_us": 2_400_000,
                "data": {"of": "user.mid_speech_hangup", "nth": 2, "us": 300_000, "detail": None},
            },
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "user.hangup",
                "t_us": 2_400_000,
                "data": {},
            },
        ],
    )
    ev_hangup[0]["data"]["scenario"]["faults"] = [
        {"of": "user.mid_speech_hangup", "nth": 2, "us": 300_000}
    ]
    ev_hangup = _seal(ev_hangup)
    rep = check(ev_hangup)
    assert rep.valid
    assert rep.outcome("L2") == PASS

    # M1 realtime truncation clips sink playout at hangup.
    ev_trunc = _minimal_ledger(
        hangup_us=2_400_000,
        playout_start_us=2_000_000,
        playout_end_us=3_000_000,
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "llm",
                "kind": "realtime.truncated",
                "t_us": 2_400_000,
                "data": {"item_id": "rt_1", "call": 1, "utterance": 1, "audio_end_ms": 400},
            }
        ],
    )
    ev_trunc[0]["data"]["contracts"] = {"M1": {"ahead_us": 0, "behind_us": 0}}
    ev_trunc = _seal(ev_trunc)
    m1_verdicts = check(ev_trunc).results["M1"].verdicts
    rt_v = next(v for v in m1_verdicts if "realtime_item" in v.instance)
    assert rt_v.outcome == PASS
    assert rt_v.measures["sink_played_us"] == 400_000

    # AL5: replaying the same word stamp across two segments is refused by ledger validation
    # and deduplicated (keeping first completion) by View / Playing.
    ev_dup = _minimal_ledger(
        playout_start_us=2_000_000,
        playout_end_us=3_000_000,
        words_completed_us=[2_300_000, 2_600_000, 3_000_000],
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "sink",
                "kind": "playout.started",
                "t_us": 3_100_000,
                "data": {"segment": 2, "utterance": 1},
            },
            {
                "schema": ledger.SCHEMA,
                "source": "sink",
                "kind": "playout.finished",
                "t_us": 3_400_000,
                "data": {
                    "segment": 2,
                    "utterances": [1],
                    "words_played": [1],
                    "words_completed_us": [3_400_000],
                    "word_cut": None,
                    "word_cut_samples": 0,
                    "text_played": "Hello",
                    "pushed_us": 300_000,
                    "position_us": 300_000,
                    "interrupted": False,
                    "audible": True,
                },
            },
        ],
    )
    assert any("more than once" in err for err in schema.validate(ev_dup))
    v_dup = View(ev_dup)
    assert v_dup.playout(1).played == 3
    assert v_dup.playout(1).completed_us[0] == 2_300_000
    assert sum(s.played for s in v_dup.heard_segments()) == 3


# ---------------------------------------------------------------------------
# 3. Payload sameness and recorder agreement (TD7, Sec. 5.2 items 3-4)
# ---------------------------------------------------------------------------


def test_payload_sameness_and_recorder_agreement():
    pairs = [
        ({"a": 1, "b": 2}, {"b": 2, "a": 1}, True),
        ({"flag": True}, {"flag": 1}, False),
        ({"flag": False}, {"flag": 0}, False),
        ({"n": 1}, {"n": 1.0}, True),
        ({"nested": [{"x": True}, {"y": 2}]}, {"nested": [{"x": 1}, {"y": 2}]}, False),
    ]
    for left, right, expected in pairs:
        assert ledger.same_value(left, right) is expected
        assert (ledger.value_key(left) == ledger.value_key(right)) is expected
        assert m2_tools._same_arguments(json.dumps(left), json.dumps(right)) is expected
        assert _match_value(left, right) is expected
        item_a = crosscheck._item(
            {"type": "function_call", "name": "f", "arguments": json.dumps(left), "call_id": "c1"}
        )
        item_b = crosscheck._item(
            {"type": "function_call", "name": "f", "arguments": json.dumps(right), "call_id": "c1"}
        )
        assert (item_a == item_b) is expected
        ev_a = _minimal_ledger(payload=left)
        ev_b = _minimal_ledger(payload=right)
        assert (not crosscheck.effect_diffs(ev_a, ev_b)) is expected
        assert (
            metamorphic._committed_effects(ev_a) == metamorphic._committed_effects(ev_b)
        ) is expected

    # Recorder stops collapsing dates, times, decimals, UUIDs, enums, and sets.
    class Color(enum.Enum):
        RED = "red"

    d1, d2 = datetime.date(2026, 12, 8), datetime.date(2026, 12, 9)
    dt1 = datetime.datetime(2026, 12, 8, 12, 0, tzinfo=datetime.timezone.utc)
    t1 = datetime.time(9, 30)
    dec1, dec2 = decimal.Decimal("1.50"), decimal.Decimal("2.50")
    u1, u2 = (
        uuid.UUID("00000000-0000-0000-0000-000000000001"),
        uuid.UUID("00000000-0000-0000-0000-000000000002"),
    )
    assert ledger.json_value(d1) != ledger.json_value(d2)
    assert ledger.json_value(d1) == {"__type__": "date", "value": "2026-12-08"}
    assert ledger.json_value(dt1)["__type__"] == "datetime"
    assert ledger.json_value(t1) == {"__type__": "time", "value": "09:30:00"}
    assert ledger.json_value(dec1) != ledger.json_value(dec2)
    assert ledger.json_value(u1) != ledger.json_value(u2)
    assert ledger.json_value(Color.RED) == {"__type__": "enum", "enum": "Color", "value": "red"}
    assert ledger.json_value(Color.RED) != ledger.json_value("red")
    assert ledger.json_value({3, 1, 2}) == ledger.json_value({2, 3, 1})
    assert ledger.json_value({3, 1, 2}) == {"__type__": "set", "value": [1, 2, 3]}
    assert ledger.json_value(frozenset({"b", "a"})) == {
        "__type__": "frozenset",
        "value": ["a", "b"],
    }

    # Colliding stringified dict keys (1 and "1") are refused at the recorder.
    with pytest.raises(ValueError, match="duplicate JSON key"):
        ledger.json_value({1: "a", "1": "b"})


# ---------------------------------------------------------------------------
# 4. Transcript definition agreement (RT6, Sec. 5.2 item 7)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", False),
        ("   ", False),
        ("\t\n ", False),
        ("\u200b", False),
        ("...", False),
        ("hello", True),
        ("42", True),
        ("日本語", True),
    ],
)
def test_transcript_definition_agreement_across_all_readers(text: str, expected: bool):
    assert has_transcript(text) is expected

    speech = UserSpeech(0.5, 1.5, text)
    assert speech.owes_reply is expected

    if not expected:
        with pytest.raises(ValueError, match="expects_reply"):
            check_transcript(UserSpeech(0.5, 1.5, text, expects_reply=True))
        with pytest.raises(ValueError, match="expects_reply"):
            Turn(text, expects_reply=True)

    case_doc = {
        "schema": cases.SCHEMA,
        "scenario": "mod:fn",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": text,
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "settings": {},
        "contracts": {},
    }
    assert (not cases.validate(case_doc)) is expected

    # View / Speech.noise & Speech.words
    ev = _minimal_ledger()
    ev[0]["data"]["scenario"]["speeches"][0]["transcript"] = text
    sp = View(ev).speeches[0]
    assert (not sp.noise) is expected
    assert bool(sp.words) is expected

    # Search anchors
    pts = anchors(ev[0]["data"]["scenario"], ev[0]["data"]["scenario"]["speeches"][0])
    assert ("transcript" in pts) is expected

    # STT transcripts + Recognition.deliver + Realtime timeline (all on virtual clock)
    interims = [tr for tr in transcripts([speech]) if not tr.final]
    assert bool(interims) is expected

    # Wire codec user speech matching
    existing = [{"type": "message", "role": "user", "text": text, "speeches": [0]}]
    wire = openai_item_to_ledger(
        {"type": "message", "id": "m2", "role": "user", "content": [{"text": text}]},
        existing,
        {},
    )
    assert wire is not None
    assert bool(wire["speeches"]) is expected

    # Recognition.deliver and ScriptedRealtimeServer.timeline both skip non-transcripts
    from earful.scripted.clock import run_virtual

    delivered: list[str] = []
    rt_finals: list[str] = []

    async def _run() -> None:
        rt_ledger = ledger.Ledger(lambda: 0)
        rt_events = ScriptedRealtimeServer(
            rt_ledger,
            lambda _req: None,  # type: ignore[arg-type,return-value]
            [],
            [speech],
            WorldOrigin(rt_ledger),
            vad_min_speech_us=50_000,
            vad_min_silence_us=200_000,
        ).timeline()
        rt_finals.extend(e.text for e in rt_events if e.kind == "final")
        rec = Recognition([speech])

        async def _send(_listener: Any, event: Any) -> None:
            delivered.append(event.text)

        await rec.deliver(0, lambda _t: ["sink"], _send)

    run_virtual(_run)
    assert bool(rt_finals) is expected
    assert bool(delivered) is expected


# ---------------------------------------------------------------------------
# 5. Delay limit & metamorphic status agreement (SR3, SR4, SR9, TD3, TD4)
# ---------------------------------------------------------------------------


def _keyed_case() -> cases.Case:
    return {
        "schema": cases.SCHEMA,
        "scenario": "mod:fn",
        "seed": 1,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_000_000,
                "transcript": "Hi there.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "settings": {},
        "contracts": {},
    }


def test_delay_limit_and_metamorphic_statuses_agreement(tmp_path: Path):
    case = _keyed_case()

    # SR9: faulted_versions respects delay_limit_us and records not_built.
    not_built: list[str] = []
    ev_slow = _minimal_ledger(mode="keyed", payload={"n": 1})
    for e in ev_slow:
        if e["kind"] == "effect.requested":
            e["data"]["latency_us"] = 9_500_000
    variants = faulted_versions(
        case,
        ev_slow,
        ["backend.timeout"],
        1_000_000,
        delay_limit_us=10_000_000,
        not_built=not_built,
    )
    assert all((f["us"] or 0) <= 10_000_000 for v in variants for f in v.case["faults"])
    assert not_built

    # SearchSpace raises when checked directly with a value over limit.
    with pytest.raises(ValueError, match="delay_limit_us"):
        SearchSpace(1_500_000).check(2_000_000, "backend.latency 1")

    # explore() summary exposes not_built when delay_limit_us skips variants.
    found_lim = search.explore(
        case,
        lambda _c: _minimal_ledger(mode="keyed", payload={"n": 1}),
        variables=(),
        faults=("backend.timeout",),
        delay_limit_us=1_500_000,
        wait_us=1_000_000,
    )
    assert found_lim.not_built
    assert found_lim.summary()["not_built"] == found_lim.not_built
    for tried in found_lim.tried:
        for d in tried.candidate.case["delays"]:
            assert d["us"] <= 1_500_000
        for f in tried.candidate.case["faults"]:
            assert (f["us"] or 0) <= 1_500_000

    # Random search respects delay_limit_us for waits and delays.
    rand_cands = sample_random_candidates(
        case,
        _minimal_ledger(mode="keyed", payload={"n": 1}),
        ("backend.latency", "speech.stt_delay"),
        ("backend.timeout", "backend.drop"),
        samples=15,
        wait_us=400_000,
        delay_limit_us=600_000,
    )
    for cand in rand_cands:
        for f in cand.case["faults"]:
            assert (f["us"] or 0) <= 600_000
        for d in cand.case["delays"]:
            assert d["us"] <= 600_000

    # TD4: budget stop -> incomplete, not pass; passed is False.
    rep_budget = metamorphic.metamorphic(
        case,
        lambda _c: _minimal_ledger(mode="keyed", payload={"n": 1}),
        relations=("noise-invariance",),
        max_runs=2,
    )
    assert not rep_budget.passed
    assert rep_budget.results[0].status == "incomplete"
    assert rep_budget.results[0].candidates_tried == 1
    assert rep_budget.results[0].candidates_judged == 1

    # Variant past delay_limit_us in retry-idempotency -> incomplete.
    rep_lim = metamorphic.metamorphic(
        case,
        lambda _c: _minimal_ledger(mode="keyed", payload={"n": 1}),
        relations=("retry-idempotency",),
        wait_us=1_000_000,
        delay_limit_us=1_200_000,
    )
    assert not rep_lim.passed
    assert rep_lim.results[0].status == "incomplete"
    assert rep_lim.results[0].candidates_not_built == 1

    # Invalid baseline gets its own status "invalid_baseline".
    def invalid_base(_c: cases.Case) -> list[dict[str, Any]]:
        ev = _minimal_ledger(mode="keyed", payload={"n": 1})
        ev[-1]["data"]["harness_errors"] = ["boom"]
        return ev

    rep_bad_base = metamorphic.metamorphic(case, invalid_base, relations=("noise-invariance",))
    assert not rep_bad_base.passed
    assert rep_bad_base.results[0].status == "invalid_baseline"

    # SR4 & TD3: invalid variant is unjudged (incomplete), NOT a failure or reproduction.
    def invalid_variant(c: cases.Case) -> list[dict[str, Any]]:
        ev = _minimal_ledger(mode="keyed", payload={"n": 1})
        if c["faults"] or any(not has_transcript(s["transcript"]) for s in c["speeches"]):
            ev[-1]["data"]["harness_errors"] = ["lost audio"]
        return ev

    rep_inv = metamorphic.metamorphic(
        case, invalid_variant, relations=("noise-invariance", "retry-idempotency"), shrink=False
    )
    assert not rep_inv.passed
    assert [r.status for r in rep_inv.results] == ["incomplete", "incomplete"]
    assert all(r.candidates_judged == 0 for r in rep_inv.results)

    # bundle_relation.replay_pair agrees: invalid variant is unjudged, NOT reproduced.
    variant = cases.with_fault(case, "backend.timeout", 1, 100_000)
    assert variant is not None

    def buggy_retry(c: cases.Case) -> list[dict[str, Any]]:
        ev = _minimal_ledger(mode="keyed", payload={"n": 1})
        if c["faults"]:
            extra = [
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.requested",
                    "t_us": 1_960_000,
                    "data": {
                        "request": 2,
                        "intent": "book",
                        "tool": None,
                        "key": "k2",
                        "payload": {"n": 1},
                        "latency_us": 50_000,
                    },
                },
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.committed",
                    "t_us": 1_980_000,
                    "data": {
                        "request": 2,
                        "intent": "book",
                        "key": "k2",
                        "receipt": "r2",
                        "count_for_intent": 2,
                    },
                },
            ]
            ev = _seal(
                [ev[0], *sorted([*ev[1:-2], *extra], key=lambda x: x["t_us"]), ev[-2], ev[-1]]
            )
        return ev

    bdir = tmp_path / "retry_bundle"
    bundle.capture(
        bdir,
        variant,
        buggy_retry,
        Predicate("METAMORPHIC", "retry-idempotency"),
        author=case,
        max_runs=10,
        repeats=1,
    )
    kept = bundle.load(bdir)
    replayed = bundle.replay(kept, invalid_variant)
    assert not replayed.judged
    assert not replayed.reproduced
    assert replayed.invalid
    assert (
        bundle_relation.divergence("retry-idempotency")(
            _minimal_ledger(mode="keyed", payload={"n": 1}), invalid_variant(kept.minimal)
        )
        == []
    )

    # SR3: explore(..., metamorphic=True) does not duplicate a tried retry case.
    explored = search.explore(
        case,
        buggy_retry,
        variables=(),
        faults=("backend.timeout",),
        metamorphic=("retry-idempotency",),
    )
    keys = [cases.canonical(t.candidate.case) for t in explored.tried]
    assert len(keys) == len(set(keys))
    assert Predicate("METAMORPHIC", "retry-idempotency") in explored.predicates()

    # TD4 in explore(): incomplete metamorphic relation makes exploration incomplete.
    explored_cut = search.explore(
        case,
        lambda _c: _minimal_ledger(mode="keyed", payload={"n": 1}),
        variables=(),
        faults=(),
        metamorphic=("noise-invariance",),
        max_runs=2,
    )
    assert not explored_cut.complete
    assert explored_cut.not_run >= 1
