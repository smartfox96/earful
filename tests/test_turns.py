"""Relative turns calibrate against the replies a particular policy actually produces."""

import json
from dataclasses import dataclass, replace

import pytest

from earful import Turn
from earful.scripted.case import Case
from earful.scripted.turns import resolve_turns
from earful.scripted.world import UserSpeech


def test_duration_and_after_reply_fields():
    assert [Turn(t).resolved_duration for t in ("", "a b", "a b c d")] == [0.8, 0.8, 1.4]
    assert Turn("", duration=0.2).resolved_duration == 0.2
    fields = {
        "gap": 1,
        "duration": 2,
        "barge_in": 0,
        "stt_delay": 3,
        "expects_reply": False,
        "backchannel": True,
        "retires": ("order",),
    }
    assert UserSpeech.after_reply("Yes", **fields) == Turn("Yes", **fields)


@pytest.mark.parametrize(
    "text,options,why",
    [
        ("ok", {"gap": -1}, "gap"),
        ("", {"duration": 0}, "duration must be positive"),
        ("", {"duration": -1}, "duration"),
        ("", {"barge_in": -1}, "barge_in"),
        (None, {}, "transcript must be a string"),
        (" ", {"expects_reply": True}, "expects_reply"),
        ("", {"gap": True}, "gap"),
        ("", {"stt_delay": float("nan")}, "stt_delay"),
        ("", {"retires": "intent"}, "retires"),
    ],
)
def test_turn_refuses_invalid_fields(text, options, why):
    with pytest.raises(ValueError, match=why):
        Turn(text, **options)


def test_relative_turn_validates_the_entire_script_before_calibration():
    case = Case(
        "invalid", speeches=[Turn("First"), UserSpeech(-2, 3, "Later")], policy=lambda _: None
    )
    with pytest.raises(ValueError, match="start"):
        resolve_turns(case, 3, lambda *_: pytest.fail("ran prefix"))
    with pytest.raises(ValueError, match="policy must be callable"):
        resolve_turns(replace(case, policy=None), 3, lambda *_: pytest.fail("ran prefix"))


def test_relative_turn_separates_vad_segments_after_unsorted_speeches():
    speeches = [UserSpeech(4, 6, ""), UserSpeech(1, 2, ""), Turn("Hello", gap=0)]

    @dataclass
    class Pipeline(Case):
        vad_stop_secs: float = 0.25

    case = Pipeline("floor", speeches=speeches, policy=lambda _: None)
    after = resolve_turns(case, 0, lambda *_: [])
    assert after.speeches[-1] == UserSpeech(6.3, 7.1, "Hello")
    assert case.speeches is speeches

    # SA11: barge_in with no playout raises instead of silently clamping after the previous speech.
    barge = Pipeline(
        "floor",
        speeches=[UserSpeech(4, 6, ""), UserSpeech(1, 2, ""), Turn("Hello", gap=0, barge_in=0)],
        policy=lambda _: None,
    )
    with pytest.raises(ValueError, match="barge_in"):
        resolve_turns(barge, 0, lambda *_: [])


def times(events, kind):
    return [e["t_us"] for e in events if e["kind"] == kind]


def check_turn_without_an_opening_greeting_and_undeclared_retirement(adapter, cases):
    case = cases.greeting()
    with pytest.raises(ValueError, match="Turn 0 sets barge_in"):
        adapter.run(replace(case, speeches=[Turn("Wait", barge_in=0.3)]))
    with pytest.raises(ValueError, match="retires undeclared intents"):
        adapter.run(replace(case, speeches=[Turn("Stop", retires=("unknown",))]))


def check_sequential_turn_follows_a_tool_result_and_barge_in_offsets_playout(adapter, cases):
    case = cases.reserve_table()
    fixed = case.speeches[0]
    case.speeches = [fixed, UserSpeech.after_reply("Thank you", gap=0.3)]
    data = adapter.Scenario.of(case).default()
    prefix = adapter.run(replace(case, speeches=[fixed])).events
    assert times(prefix, "tool.returned")
    (origin,) = times(prefix, "user.origin")
    assert (
        data["speeches"][1]["start_us"] == max(times(prefix, "playout.finished")) - origin + 300000
    )
    case = cases.barge_in_mid_word()
    case.speeches = [case.speeches[0], Turn("Stop.", barge_in=0.3, duration=1.2)]
    run = adapter.run_case(case)
    first = times(run.events, "playout.started")[0]
    (origin,) = times(run.events, "user.origin")
    assert run.events[0]["data"]["scenario"]["speeches"][1]["start_us"] == first - origin + 300000
    assert any(e["kind"] in {"playout.paused", "fw.interruption"} for e in run.events)
    assert isinstance(case.speeches[-1], Turn)


def check_record_calibrates_against_each_live_reply_once(adapter, cases, earful, tmp_path):
    path = tmp_path / "chat.json"
    case = cases.greeting()
    turns = [Turn("Hello"), Turn("Can you repeat that?")]
    case.speeches = turns
    case.policy = adapter.RecordedModel(path)
    contexts = []

    def complete(items):
        contexts.append(items)
        return adapter.Reply("This is a longer spoken reply. " * 4)

    assert earful.record(case, completer=complete, seed=8) == path
    assert len(contexts) == len(json.loads(path.read_text())["entries"]) == 2
    replay = earful.run(case, seed=8)
    assert adapter.run(replace(case, policy=complete), seed=8).events == replay.events
    assert adapter.run_case(case, seed=8).events == replay.events
    assert len(times(replay.events, "playout.finished")) == 2
    (origin,) = times(replay.events, "user.origin")
    second = replay.events[0]["data"]["scenario"]["speeches"][1]["start_us"]
    assert origin + second == times(replay.events, "playout.finished")[0] + 800000
    assert not times(replay.events, "playout.paused")
    earful.explore(case, workers=0, max_runs=1)
    assert case.speeches is turns and all(isinstance(turn, Turn) for turn in turns)


def test_named_turn_times_are_cached_by_source_and_seed(monkeypatch):
    from earful.scripted import scenario
    from earful.scripted.turns import turn_cache

    case = Case("cache", speeches=[Turn("Hello")], policy=lambda _: None)
    seen = []

    def prefix(case, seed):
        seen.append((list(case.speeches), seed))
        return []

    digest = ["first"]
    monkeypatch.setattr(scenario, "fingerprint", lambda _: digest[0])
    ref = "cache_demo:hello"
    # Without a scoped turn_cache, repeated calls do not share stale process-global state (SA10).
    resolve_turns(case, 4, prefix, ref)
    resolve_turns(case, 4, prefix, ref)
    assert len(seen) == 2
    seen.clear()
    with turn_cache():
        one = resolve_turns(case, 4, prefix, ref)
        one.speeches.clear()
        two = resolve_turns(case, 4, prefix, ref)
        assert len(two.speeches) == 1 and len(seen) == 1
        resolve_turns(case, 5, prefix, ref)
        digest[0] = "edited"
        resolve_turns(case, 4, prefix, ref)
    assert seen == [([], 4), ([], 5), ([], 4)]
