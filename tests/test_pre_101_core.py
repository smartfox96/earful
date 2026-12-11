"""Regression tests for Workstream 1 pre-1.0.1 core checker, wording, and semantic_vad fixes."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from earful import ContextPolicy, expect
from earful.core.checker import NOT_EXERCISED, PASS, View, check, l1_faults
from earful.core.checker.playing import Playing
from earful.core.checker.records import Playout, Segment, Spoken, Utterance
from earful.core.checker.wording import (
    has_spoken_stems,
    is_tts_transformed,
    map_remembered_words,
    project_word_span,
    spoken_words_of,
    strip_tts_markup,
)
from earful.core.semantic_vad import TurnDetectionSpec, is_complete_clause, parse_turn_detection
from earful.core.temporal_view import Trace

GOLDENS = Path(__file__).parent / "golden"


def _seal(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run = events[0]["run"]
    for i, ev in enumerate(events):
        ev["seq"] = i
        ev["run"] = run
    return events


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _fixed() -> list[dict[str, Any]]:
    return _load_jsonl(GOLDENS / "lk-1.5.7.book_then_interrupt.ledger.normalized.jsonl")


def _barge() -> list[dict[str, Any]]:
    return _load_jsonl(GOLDENS / "lk-1.5.7.barge_in_mid_word.ledger.normalized.jsonl")


def _of(events: list[dict[str, Any]], kind: str, index: int = 0) -> dict[str, Any]:
    return [e for e in events if e["kind"] == kind][index]


def test_wording_inline_tags_trailing_emoji_and_interrupted_markdown() -> None:
    assert strip_tts_markup('Wait.<break time="500ms"/>Okay') == "Wait. Okay"
    assert strip_tts_markup('<speed ratio="1.2">Hello world</speed>') == "Hello world"
    assert not has_spoken_stems("😊 👍")
    assert not has_spoken_stems('<break time="500ms"/>')
    assert has_spoken_stems("Hello")

    # Pre-split markup stripping recognizes <speed ratio="1.2">Hello world</speed>.
    tag_item = Spoken(
        "reply 1",
        {"reply": 1},
        ["<speed", 'ratio="1.2">Hello', "world</speed>"],
        {"seq": 1},
        1,
        [Utterance(1, {"data": {}}, 1, 0, ["Hello", "world"], [1, 2])],
    )
    assert is_tts_transformed(tag_item)
    assert spoken_words_of(tag_item) == ["Hello", "world"]

    # Trailing emoji stripped by TTS does not trigger M1/rule 5.
    emoji_item = Spoken(
        "reply 1",
        {"reply": 1},
        ["Hello", "there!", "😊"],
        {"seq": 1},
        1,
        [Utterance(1, {"data": {}}, 1, 0, ["Hello", "there!"], [1, 2])],
    )
    assert is_tts_transformed(emoji_item)
    assert spoken_words_of(emoji_item) == ["Hello", "there!"]

    # Truncated plain streaming TTS is NOT misclassified as transformed.
    trunc_item = Spoken(
        "reply 1",
        {"reply": 1},
        ["Hello", "there", "friend"],
        {"seq": 1},
        1,
        [Utterance(1, {"data": {}}, 1, 0, ["Hello", "there"], [1, 2])],
    )
    assert not is_tts_transformed(trunc_item)
    assert spoken_words_of(trunc_item) == ["Hello", "there", "friend"]

    # Interrupted markdown-prefixed streaming TTS preserves unsynthesized stems for M1/rule 3.
    md_item = Spoken(
        "reply 1",
        {"reply": 1},
        ["**Hello**", "world,", "welcome", "to", "support", "today"],
        {"seq": 1},
        1,
        [Utterance(1, {"data": {}}, 1, 0, ["Hello", "world,"], [1, 2])],
    )
    assert is_tts_transformed(md_item)
    assert spoken_words_of(md_item) == ["Hello", "world,", "welcome", "to", "support", "today"]


def test_m1_interrupted_markdown_catches_unplayed_memory_and_zero_stem_passes() -> None:
    events = _barge()
    resp1 = next(e for e in events if e["kind"] == "llm.response" and e["data"]["call"] == 1)
    # Prefix reply 1 with markdown and truncate tts.synthesized to its first 2 words.
    raw_text = "**Here** is the full menu for dinner tonight."
    resp1["data"]["text"] = raw_text
    utt1 = _of(events, "tts.synthesized", 0)
    utt1["data"]["text"] = "Here is"
    utt1["data"]["stamps"] = utt1["data"]["stamps"][:2]
    utt1["data"]["word_samples"] = utt1["data"]["word_samples"][:2]
    fin = _of(events, "playout.finished", 0)
    fin["data"]["words_played"] = list(utt1["data"]["stamps"])
    fin["data"]["words_completed_us"] = fin["data"]["words_completed_us"][:2]
    fin["data"]["word_cut"] = None
    fin["data"]["text_played"] = "Here is"
    # Agent erroneously commits ALL 8 words to memory.
    for ev in events:
        if ev["kind"] in ("llm.request", "history.final"):
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant" and any(
                    p.get("call") == 1 for p in item.get("parts", ())
                ):
                    item["text"] = raw_text
                    item["parts"] = [{"call": 1, "from": 0, "to": len(raw_text), "utterance": None}]
        elif ev["kind"] == "memory.committed" and any(
            p.get("call") == 1 for p in ev["data"]["item"].get("parts", ())
        ):
            ev["data"]["item"]["text"] = raw_text
            ev["data"]["item"]["parts"] = [
                {"call": 1, "from": 0, "to": len(raw_text), "utterance": None}
            ]
    report = check(_seal(events))
    assert "M1/rule 3" in report.broken()

    # Zero-spoken-stem reply with no audio does not trigger M1/rule 4.
    zero = _fixed()
    r2 = next(e for e in zero if e["kind"] == "llm.response" and e["data"]["call"] == 2)
    r2["data"]["text"] = "😊 👍"
    r2["data"]["claims"] = []
    # Remove reply 2's TTS and playout so first_audible_us is None.
    utt2_nums = {
        e["data"]["utterance"]
        for e in zero
        if e["kind"] == "tts.synthesized" and e["data"]["call"] == 2
    }
    zero = [
        e
        for e in zero
        if not (e["kind"] == "tts.synthesized" and e["data"]["utterance"] in utt2_nums)
        and not (
            e["kind"].startswith("playout.")
            and (
                e["data"].get("utterance") in utt2_nums
                or any(u in utt2_nums for u in e["data"].get("utterances", ()))
            )
        )
    ]
    for ev in zero:
        if ev["kind"] == "memory.committed" and any(
            p.get("call") == 2 for p in ev["data"]["item"].get("parts", ())
        ):
            ev["data"]["item"]["text"] = "😊 👍"
            ev["data"]["item"]["parts"] = [{"call": 2, "from": 0, "to": 3, "utterance": None}]
        elif ev["kind"] == "history.final":
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant" and any(
                    p.get("call") == 2 for p in item.get("parts", ())
                ):
                    item["text"] = "😊 👍"
                    item["parts"] = [{"call": 2, "from": 0, "to": 3, "utterance": None}]
    rep_zero = check(_seal(zero))
    assert "M1/rule 4" not in rep_zero.broken()


def test_a3_and_temporal_word_projection_and_cross_segment_phrase() -> None:
    assert project_word_span(
        "- **Your** booking is confirmed!", ["Your", "booking", "is", "confirmed!"], 1, 4
    ) == (0, 3)

    events = _fixed()
    resp2 = next(e for e in events if e["kind"] == "llm.response" and e["data"]["call"] == 2)
    # Prepend a bullet token stripped by TTS; claim shifts to raw indices [1, 4] -> spoken [0, 3].
    resp2["data"]["text"] = "- " + resp2["data"]["text"]
    for c in resp2["data"]["claims"]:
        c["first_word"] += 1
        c["last_word"] += 1
    rep = check(_seal(events))
    assert rep.outcome("A3") == PASS
    assert len(rep.results["A3"].verdicts) >= 1

    trace = Trace(events)
    assert trace.matches(expect.word_played(claim="book-table-1"))

    # Cross-segment phrase matching in Trace: split playout of reply 2 across two segments.
    split = _fixed()
    fin = next(
        e
        for e in split
        if e["kind"] == "playout.finished"
        and any(
            u["data"]["call"] == 2
            for u in split
            if u["kind"] == "tts.synthesized" and u["data"]["utterance"] in e["data"]["utterances"]
        )
    )
    half = len(fin["data"]["words_played"]) // 2
    fin_a = copy.deepcopy(fin)
    fin_b = copy.deepcopy(fin)
    fin_a["data"]["words_played"] = fin["data"]["words_played"][:half]
    fin_a["data"]["words_completed_us"] = fin["data"]["words_completed_us"][:half]
    fin_b["data"]["segment"] = fin["data"]["segment"] + 10
    fin_b["data"]["words_played"] = fin["data"]["words_played"][half:]
    fin_b["data"]["words_completed_us"] = fin["data"]["words_completed_us"][half:]
    idx = split.index(fin)
    split[idx : idx + 1] = [fin_a, fin_b]
    tr = Trace(_seal(split))
    assert tr.matches(expect.word_played(text="table is booked"))


def test_m2_turn_over_semantic_vad_late_eou_and_stt_delivery_order() -> None:
    events = _barge()
    # semantic_vad eagerness="low" on an incomplete clause extends turn_over_us to 2.45s.
    events[0]["data"]["scenario"]["session"]["extra_options"] = {
        "realtime_turn_detection": {"type": "semantic_vad", "eagerness": "low"}
    }
    events[0]["data"]["scenario"]["speeches"][0]["transcript"] = "Book a table and"
    _of(events, "user.transcript_final", 0)["data"]["text"] = "Book a table and"
    view = View(_seal(events))
    s0 = view.speeches[0]
    t0 = max(s0.end, s0.delivery["t_us"])
    assert view.turn_over_us(s0) >= t0 + 2_450_000

    # Same-instant and out-of-order STT delivery pass M2/rule a in delivery order.
    reordered = _barge()
    f0 = _of(reordered, "user.transcript_final", 0)
    f1 = _of(reordered, "user.transcript_final", 1)
    # Delay speech 0's final transcript to the exact same instant as speech 1's.
    f0["t_us"] = f1["t_us"]
    req2 = next(e for e in reordered if e["kind"] == "llm.request" and e["data"]["call"] == 2)
    user_items = [i for i in req2["data"]["items"] if i.get("role") == "user"]
    assert len(user_items) >= 2
    # Swap user items order in req2 to [1, 0] — valid on same-instant tie.
    i0 = req2["data"]["items"].index(user_items[0])
    i1 = req2["data"]["items"].index(user_items[1])
    req2["data"]["items"][i0], req2["data"]["items"][i1] = (
        req2["data"]["items"][i1],
        req2["data"]["items"][i0],
    )
    rep = check(_seal(reordered))
    assert "M2/rule a" not in rep.broken()


def test_m2_intra_item_part_order_and_sub_min_speech_segment_start() -> None:
    # Intra-item out-of-order assistant parts within one message are caught by M2/rule c.
    events = _fixed()
    hist = _of(events, "history.final")
    # Combine reply 2 before reply 1 inside a single assistant message.
    r1 = next(e for e in events if e["kind"] == "llm.response" and e["data"]["call"] == 1)
    r2 = next(e for e in events if e["kind"] == "llm.response" and e["data"]["call"] == 2)
    t2, t1 = r2["data"]["text"], r1["data"]["text"]
    combined = f"{t2} {t1}"
    hist["data"]["items"] = [i for i in hist["data"]["items"] if i.get("role") != "assistant"] + [
        {
            "id": "msg-combined",
            "type": "message",
            "role": "assistant",
            "text": combined,
            "interrupted": False,
            "parts": [
                {"call": 2, "from": 0, "to": len(t2), "utterance": None},
                {"call": 1, "from": len(t2) + 1, "to": len(combined), "utterance": None},
            ],
        }
    ]
    rep = check(_seal(events))
    assert "M2/rule c" in rep.broken()

    # Sub-min_speech_us speech still gets segment_start == speech.start (not 0).
    short = _barge()
    short[0]["data"]["scenario"]["speeches"][0]["end_us"] = (
        short[0]["data"]["scenario"]["speeches"][0]["start_us"] + 10_000
    )
    v = View(_seal(short))
    assert v.speeches[0].segment_start == v.speeches[0].start
    assert v.speeches[0].segment_start > 0


def test_l1_background_effect_timeout_clamped_to_tool_return() -> None:
    events = _fixed()
    requested = _of(events, "effect.requested", 0)
    tool_ret = _of(events, "tool.returned", 0)
    timed_out = {
        "schema": events[0]["schema"],
        "t_us": tool_ret["t_us"] + 5_000_000,
        "source": "backend",
        "kind": "effect.timed_out",
        "data": {
            "request": requested["data"]["request"],
            "intent": requested["data"]["intent"],
            "key": requested["data"]["key"],
            "after_us": 5_000_000,
        },
    }
    events.insert(-1, timed_out)
    v = View(_seal(events))
    t0 = v.tools[requested["data"]["tool"]]
    # Background timeout after tool.returned must NOT add 5s to tool_wait_us.
    assert l1_faults.tool_wait_us(v, [t0]) == 0


def test_playing_zero_word_prefix_word0_pause_and_realtime_truncation() -> None:
    # Zero-word utterance [1, 2] -> utterance 2 starts at segment.started.
    view = Playing()
    u1 = Utterance(1, {"data": {"word_samples": [], "sample_rate": 24000}}, 1, 0, [], [])
    u2 = Utterance(
        2,
        {"data": {"word_samples": [2400, 2400], "sample_rate": 24000}},
        2,
        0,
        ["hi", "there"],
        [10, 11],
    )
    view.utterances = {1: u1, 2: u2}
    view.commands = []
    view.hangup = None
    view.end = {"seq": 99, "t_us": 1_000_000}
    seg = Segment(
        1,
        started={"seq": 5, "t_us": 100_000, "data": {"segment": 1, "utterance": 1}},
        pauses=[({"seq": 6, "t_us": 100_000}, {"seq": 7, "t_us": 150_000})],
        finished={
            "seq": 8,
            "t_us": 400_000,
            "data": {
                "segment": 1,
                "utterances": [1, 2],
                "audible": True,
                "interrupted": False,
                "position_us": 200_000,
                "words_played": [10, 11],
                "words_completed_us": [250_000, 350_000],
                "word_cut": None,
                "text_played": "hi there",
            },
        },
    )
    view.segments = {1: seg}
    playout = Playout("reply 2", [u2])
    view._account(playout, u2, 0)
    assert playout.first_audible_us == 100_000
    # Pause at t_us == first_audible_us before word 0 delays word 0's start to 150_000.
    assert view.word_start_us(playout, 0) == 150_000

    # Multi-utterance segment attributes realtime.truncated played_us only to target utterance.
    u_a = Utterance(
        1, {"data": {"word_samples": [24000], "sample_rate": 24000}}, 1, 0, ["one"], [1]
    )
    u_b = Utterance(
        2,
        {"data": {"word_samples": [12000, 12000], "sample_rate": 24000}},
        2,
        0,
        ["two", "three"],
        [2, 3],
    )
    view2 = Playing()
    view2.utterances = {1: u_a, 2: u_b}
    view2.commands = []
    view2.hangup = None
    view2.end = {"seq": 99, "t_us": 3_000_000}
    view2.segments = {
        1: Segment(
            1,
            started={"seq": 5, "t_us": 0, "data": {"segment": 1, "utterance": 1}},
            finished={
                "seq": 8,
                "t_us": 1_700_000,
                "data": {
                    "segment": 1,
                    "utterances": [1, 2],
                    "audible": True,
                    "interrupted": True,
                    "position_us": 1_700_000,
                    "words_played": [1, 2],
                    "words_completed_us": [1_000_000, 1_500_000],
                    "word_cut": 3,
                    "text_played": "one two",
                },
            },
        )
    }
    heard = view2.heard_segments()
    assert view2.segment_played_us_for(heard[0], {1}) == 1_000_000
    assert view2.segment_played_us_for(heard[0], {2}) == 700_000

    # Open segment at run.end reports NO_VERDICT (run-ended) for realtime.truncated, not M1/rule 3.
    rt = _fixed()
    fin_last = _of(rt, "playout.finished", 1)
    utt_open = fin_last["data"]["utterances"][0]
    rt.remove(fin_last)
    rt.insert(
        -1,
        {
            "schema": rt[0]["schema"],
            "t_us": rt[-1]["t_us"],
            "source": "llm",
            "kind": "realtime.truncated",
            "data": {
                "item_id": "item_open",
                "audio_end_ms": 500,
                "utterance": utt_open,
                "call": None,
            },
        },
    )
    rep_open = check(_seal(rt))
    rt_verdicts = [v for v in rep_open.results["M1"].verdicts if "realtime_item" in v.instance]
    assert len(rt_verdicts) == 1
    assert rt_verdicts[0].outcome == NOT_EXERCISED
    assert rt_verdicts[0].findings[0].code == "run-ended"


def test_semantic_vad_hardening() -> None:
    # Rejects NaN, Inf, and negative silence_duration_ms.
    for bad in (float("nan"), float("inf"), float("-inf"), -1, -0.5):
        with pytest.raises(ValueError):
            parse_turn_detection({"type": "server_vad", "silence_duration_ms": bad})
    assert parse_turn_detection(
        {"type": "server_vad", "silence_duration_ms": 0}
    ) == TurnDetectionSpec("server_vad", silence_us=0)

    # Detects explicit turn_detection=None on typed objects (dataclass / namespace / Pydantic).
    @dataclass
    class TypedSession:
        turn_detection: Any = None

    assert parse_turn_detection(TypedSession(turn_detection=None)) == TurnDetectionSpec("disabled")
    assert parse_turn_detection(SimpleNamespace(turn_detection=None)) == TurnDetectionSpec(
        "disabled"
    )

    class FakePydantic:
        def __init__(self, *, set_td: bool) -> None:
            self.turn_detection = None
            self.model_fields_set = {"turn_detection"} if set_td else set()

    assert parse_turn_detection(FakePydantic(set_td=True)) == TurnDetectionSpec("disabled")
    assert parse_turn_detection(FakePydantic(set_td=False)) is None

    # CJK/European closers and two-dot / spaced ellipses.
    assert is_complete_clause("「はい。」")
    assert is_complete_clause("『完了！』")
    assert is_complete_clause("«Oui.»")
    assert is_complete_clause("（了解。）")
    assert not is_complete_clause("Wait..")
    assert not is_complete_clause("Wait . . .")
    assert not is_complete_clause("Wait . .")


@pytest.mark.parametrize(
    ("raw", "spoken", "bounds", "expected"),
    [
        ("- alpha beta", ["-", "alpha", "beta"], (1, 2), (1, 2)),
        ("- alpha beta", ["alpha", "beta", "!"], (1, 2), (0, 1)),
        ("- alpha beta", ["intro", "alpha", "beta"], (1, 2), (1, 2)),
        ("- alpha beta", ["…", "alpha", "beta"], (2, 2), (2, 2)),
        ("- alpha beta", ["alpha"], (1, 2), (0, 0)),
        ("- alpha beta", ["alpha"], (2, 2), (2, 2)),
        ("<break/> alpha beta", [], (1, 2), (1, 2)),
        ("- unrelated", ["a", "b"], (1, 1), (1, 1)),
    ],
)
def test_claim_span_uses_only_matching_spoken_words(raw, spoken, bounds, expected):
    assert project_word_span(raw, spoken, *bounds) == expected


@pytest.mark.parametrize(
    ("raw", "voiced", "transformed"),
    [
        ("**One** two", "One three", False),
        ("**One** two", "one two", False),
        ("One", "One more", False),
        ("", "One", False),
        ("One", "", False),
        ("**One** two", "One two", True),
    ],
)
def test_tts_transforms_preserve_the_order_and_case_of_word_stems(raw, voiced, transformed):
    utterance = Utterance(1, {"data": {}}, 1, 0, voiced.split(), [])
    item = Spoken("reply 1", {"reply": 1}, raw.split(), {"seq": 1}, 1, [utterance])
    assert is_tts_transformed(item) is transformed


@pytest.mark.parametrize(
    ("kind", "nth", "when", "extra"),
    [
        ("llm.stall", 1, 220, 0),
        ("turn.late_eou", 1, 199, 50),
        ("turn.late_eou", 2, 199, 0),
        ("turn.late_eou", 2, 200, 50),
        ("turn.late_eou", 2, 300, 50),
        ("turn.late_eou", 2, 301, 0),
    ],
)
def test_late_eou_matches_the_target_or_the_current_turn_window(kind, nth, when, extra):
    view = View(_barge())
    first = view.speeches[0]
    first.start, first.end, first.final = 100, 200, None
    view.speeches = [first]
    view.providers["vad"]["min_silence_us"] = 0
    view.session["min_endpointing_delay_us"] = 100
    view.faults_injected = [
        {
            "kind": "fault.injected",
            "seq": 2,
            "t_us": when,
            "data": {"of": kind, "nth": nth, "us": 50},
        }
    ]
    assert view.turn_over_us(first) == 300 + extra


@pytest.mark.parametrize(("next_start", "turn_over"), [(299, 449), (300, 300), (301, 300)])
def test_speech_starting_before_turn_over_extends_the_turn(next_start, turn_over):
    view = View(_barge())
    first, second = view.speeches
    first.start, first.end, first.final = 100, 200, None
    second.start, second.end, second.final = next_start, next_start + 50, None
    view.providers["vad"]["min_silence_us"] = 0
    view.session["min_endpointing_delay_us"] = 100
    assert view.turn_over_us(first) == turn_over


@pytest.mark.parametrize(
    ("spoken", "remembered", "expected"),
    [
        (["alpha", "beta", "gamma"], "**alpha** b", (1, 1, False)),
        (["intro", "alpha", "beta"], "**alpha** beta", (3, 0, False)),
        (["…", "alpha", "beta"], "**alpha** beta gamma", (3, 0, False)),
        (["alpha"], "**alpha** beta gamma", (1, 0, False)),
        (["alpha"], "**alpha** b", (1, 0, False)),
    ],
)
def test_interrupted_markdown_prefix_maps_to_the_spoken_word_count(spoken, remembered, expected):
    item = Spoken("reply 1", {"reply": 1}, ["**alpha**", "beta", "gamma"], {"seq": 1}, 1)
    assert (
        map_remembered_words(item, spoken, remembered, ContextPolicy(), cut_short=True) == expected
    )


@pytest.mark.parametrize(
    ("pause_at", "resume_at", "expected"),
    [(10, 20, 20), (10, 21, 10), (11, 19, 10), (10, None, 10)],
)
def test_pause_at_first_word_start_delays_it_only_until_completion(pause_at, resume_at, expected):
    paused = {"t_us": pause_at}
    resumed = None if resume_at is None else {"t_us": resume_at}
    segment = Segment(1, started={"t_us": 10}, pauses=[(paused, resumed)])
    playout = Playout("reply 1", [], segments=[segment], completed_us={0: 20}, first_audible_us=10)
    assert Playing().word_start_us(playout, 0) == expected


@pytest.mark.parametrize(
    ("hangup", "audible", "expected_text", "expected_us"),
    [
        (None, True, "hello world", 20),
        (30, True, "hello world", 20),
        (29, True, "", 19),
        (10, True, "", 0),
        (None, False, "", 0),
    ],
)
def test_unstamped_playout_credits_text_only_when_the_audible_segment_finishes(
    hangup, audible, expected_text, expected_us
):
    view = Playing()
    view.end = {"t_us": 40}
    view.hangup = None if hangup is None else {"t_us": hangup}
    view.utterances = {1: Utterance(1, {}, 1, 0, ["hello", "world"], [])}
    view.segments = {
        1: Segment(
            1,
            started={"seq": 1, "t_us": 10},
            finished={
                "seq": 2,
                "t_us": 30,
                "data": {
                    "utterances": [1],
                    "audible": audible,
                    "position_us": 20,
                    "text_played": "hello world",
                },
            },
        )
    }
    (segment,) = view.heard_segments()
    assert segment.text_synthesized == "hello world"
    assert (segment.text_played, segment.played_us) == (expected_text, expected_us)
    assert view.segment_played_us_for(segment, {1}) == expected_us
    assert view.segment_played_us_for(segment, {2}) == 0


@pytest.mark.parametrize(
    ("linked_effect", "fault", "closed_at", "expected"),
    [
        (True, "backend.drop", None, 30),
        (True, "backend.stall", None, 80),
        (True, "http.connection_reset", None, 30),
        (True, "http.connection_reset", 100, 80),
        (True, "http.connection_reset", 101, 30),
        (True, None, None, 10),
        (False, "http.connection_reset", None, 30),
        (False, None, 70, 50),
        (False, None, None, 0),
    ],
)
def test_l1_counts_only_the_http_wait_observed_by_the_tool(
    linked_effect, fault, closed_at, expected
):
    view = View(_fixed())
    effect = next(iter(view.effects.values()))
    tool = view.tools[effect.requested["data"]["tool"]]
    tool.called["t_us"] = 0
    assert tool.outcome is not None
    tool.outcome["t_us"] = 100
    view.effects = {effect.request: effect} if linked_effect else {}
    effect.requested["t_us"] = 20
    effect.requested["data"].update(http=1, latency_us=10)
    view.http_requests = {1: {"t_us": 20, "data": {"tool": tool.tool}}}
    view.events = (
        []
        if closed_at is None
        else [{"kind": "http.client_closed", "t_us": closed_at, "data": {"request": 1}}]
    )
    if fault and fault.startswith("backend."):
        view.scenario["faults"] = [{"of": fault, "nth": effect.request, "us": 30}]
    elif fault:
        view.faults_injected = [{"t_us": 25, "data": {"of": fault, "nth": 1, "us": 30}}]
    assert l1_faults.tool_wait_us(view, [tool]) == expected


def test_http_retry_report_identifies_both_requests_and_their_intent():
    events = _load_jsonl(GOLDENS / "pc-1.17.0.http_keyed_retry.ledger.normalized.jsonl")
    view = View(events)
    requests = view.requests_for("book-table-1")
    assert [event["data"]["request"] for event in requests] == [1, 2]
    assert view.requests_for("another-booking") == []
    assert check(events).http_retries == (
        "http 2 (POST https://api.example/bookings) retried http 1 via aiohttp 3.14.5",
    )


def test_speech_schedule_is_relative_to_the_reported_origin():
    events = _barge()
    _of(events, "user.origin")["t_us"] = 5_000_000
    view = View(events)
    for speech, declared in zip(view.speeches, view.scenario["speeches"]):
        assert speech.start == 5_000_000 + declared["start_us"]
        assert speech.end == 5_000_000 + declared["end_us"]
