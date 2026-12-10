"""Unit tests for declarative provider faults, metamorphic sweeps, and differential search."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Sequence
from typing import Any

import pytest

from earful import check, cli, expect
from earful.core import case as cases
from earful.core import diff, metamorphic, schema, search
from earful.core.checker import ContractFailure
from earful.core.ledger import WITNESSES, Ledger, run_id, write_jsonl
from earful.core.predicate import Predicate
from earful.core.shrink import applied, differences


def _base_case(*, mode: str = "plain") -> cases.Case:
    return {
        "schema": cases.SCHEMA,
        "scenario": "tests.fake:scenario",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Book a table for two.",
                "stt_delay_us": 200_000,
                "expects_reply": None,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "settings": {"backend_mode": mode},
        "contracts": {},
    }


def _build_ledger(
    case: cases.Case,
    *,
    mode: str = "plain",
    spoken: list[str] | None = None,
    paused: bool = False,
    commits: int = 1,
    cancelled_tool: bool = False,
    word_timestamps: bool = False,
    injected_faults: Sequence[tuple[str, int, int | None]] = (),
) -> list[dict[str, Any]]:
    clock = [0]
    ledger = Ledger(lambda: clock[0])

    def step(us: int) -> None:
        clock[0] = max(clock[0], us)

    scenario = {
        "speeches": [
            {
                "speech": i,
                "start_us": s["start_us"],
                "end_us": s["end_us"],
                "transcript": s["transcript"],
                "stt_delay_us": s["stt_delay_us"],
                "expects_reply": bool(s["transcript"])
                if s["expects_reply"] is None
                else s["expects_reply"],
                "backchannel": s["backchannel"],
                "retires": s["retires"],
            }
            for i, s in enumerate(case["speeches"])
        ],
        "hangup_us": case["hangup_us"],
        "intents": [{"intent": "book", "tools": ["book_table"], "authorized": 1}],
        "effects": [],
        "delays": list(case["delays"]),
        "faults": list(case["faults"]),
        "witnessed_tools": ["book_table"],
        "session": {
            "min_interruption_duration_us": 500_000,
            "false_interruption_timeout_us": 1_000_000,
            "min_endpointing_delay_us": 500_000,
            "max_endpointing_delay_us": 3_000_000,
            "turn_end_delay_us": 500_000,
            "turn_detection": None,
            "extra_options": {},
        },
        "providers": {
            "vad": {"min_speech_us": 50_000, "min_silence_us": 500_000},
            "tts": {
                "seconds_per_letter_us": 60_000,
                "ttfb_us": 200_000,
                **({"word_timestamps": True} if word_timestamps else {}),
            },
            "sink": {"can_pause": True},
            "backend": {"mode": mode},
        },
    }
    ledger.append(
        "harness",
        "run.start",
        case="synthetic",
        seed=case["seed"],
        framework={"name": "synthetic", "version": "1.0", "support": "untested"},
        witnesses=list(WITNESSES),
        clock="virtual",
        scenario=scenario,
        contracts=case["contracts"],
    )
    ledger.run = run_id(ledger.events[0]["data"])
    ledger.events[0]["run"] = ledger.run

    step(0)
    ledger.append("world", "user.origin", by="microphone")
    step(550_000)
    ledger.append("world", "user.vad_start", speech=0)
    step(1_700_000)
    ledger.append("world", "user.transcript_final", speech=0, text="Book a table for two.")
    step(2_000_000)
    ledger.append("world", "user.vad_end", speech=0)

    for of, nth, us in injected_faults:
        step(clock[0] + 10_000)
        ledger.append("world", "provider.fault_injected", of=of, nth=nth, us=us)

    step(2_100_000)
    ledger.append(
        "llm",
        "llm.request",
        call=1,
        handle=1,
        step=1,
        agent="Host",
        items=[
            {
                "type": "message",
                "id": "u_0",
                "role": "user",
                "text": "Book a table for two.",
                "interrupted": False,
                "speeches": [0],
            }
        ],
    )
    step(2_200_000)
    ledger.append(
        "llm",
        "llm.response",
        call=1,
        text="",
        tool_calls=[{"name": "book_table", "arguments": '{"size":2}', "call_id": "c1"}],
        claims=[],
        ttft_us=50_000,
        duration_us=100_000,
    )
    step(2_250_000)
    ledger.append(
        "world",
        "tool.called",
        tool=1,
        name="book_table",
        arguments={"size": 2},
        call_id="c1",
    )
    for req in range(1, commits + 1):
        step(2_300_000 + req * 50_000)
        ledger.append(
            "backend",
            "effect.requested",
            request=req,
            intent="book",
            key=f"k-{req}",
            payload={"size": 2},
            tool=1,
            latency_us=100_000,
        )
        step(2_400_000 + req * 50_000)
        ledger.append(
            "backend",
            "effect.committed",
            request=req,
            intent="book",
            key=f"k-{req}",
            receipt=f"R{req}",
            count_for_intent=req,
        )
    step(2_600_000)
    if cancelled_tool:
        ledger.append("world", "tool.cancelled", tool=1, name="book_table")
    else:
        ledger.append(
            "world",
            "tool.returned",
            tool=1,
            name="book_table",
            output="ok",
            text="ok",
            expects_reply=True,
        )

    replies = ["Your table is booked."] if spoken is None else spoken
    stamp = 1
    for idx, text in enumerate(replies, 1):
        words = text.split()
        stamps = list(range(stamp, stamp + len(words)))
        stamp += len(words)
        samples = [4800] * len(words)
        started = clock[0] + 50_000
        step(started + 50_000)
        ledger.append(
            "world",
            "tts.synthesized",
            utterance=idx,
            call=None,
            part=0,
            handle=None,
            text=text,
            stamps=stamps,
            word_samples=samples,
            sample_rate=24000,
            started_us=started,
            ttfb_us=50_000,
        )
        step(started + 100_000)
        ledger.append("sink", "playout.started", segment=idx, utterance=idx)
        if paused and idx == 1:
            step(started + 200_000)
            ledger.append("sink", "playout.paused", segment=idx, played_us=100_000)
            step(started + 500_000)
            ledger.append("sink", "playout.resumed", segment=idx, played_us=100_000)
        done_times = [clock[0] + (i + 1) * 100_000 for i in range(len(words))]
        step(done_times[-1] if done_times else clock[0] + 100_000)
        ledger.append(
            "sink",
            "playout.finished",
            segment=idx,
            interrupted=False,
            audible=True,
            utterances=[idx],
            position_us=len(words) * 200_000,
            pushed_us=len(words) * 200_000,
            words_played=stamps,
            words_completed_us=done_times,
            word_cut=None,
            word_cut_samples=0,
            text_played=text,
        )

    ledger.append("harness", "history.final", read_from="synthetic", items=[])
    ledger.append(
        "harness",
        "run.end",
        stamp_errors=0,
        executor_calls=0,
        underruns=0,
        harness_errors=[],
        framework_warnings=0,
    )
    assert schema.validity(ledger.events) == []
    return ledger.events


def test_provider_fault_schema_validation_and_unapplied():
    case = _base_case()
    # Combine a backend fault and provider faults on the same occurrence index without colliding.
    c1 = cases.with_fault(case, "backend.error", 1, None)
    assert c1 is not None
    c2 = cases.with_fault(c1, "stt.trailing_interim", 1, 150_000)
    assert c2 is not None
    c3 = cases.with_fault(c2, "tts.drop_word_events", 1, None)
    assert c3 is not None
    c4 = cases.with_fault(c3, "turn.late_eou", 1, 400_000)
    assert c4 is not None
    assert cases.validate(c4) == []
    # Conflicting turn faults on the same occurrence are rejected.
    assert cases.with_fault(c4, "turn.early_eou", 1, 100_000) is None
    # Wait requirement checks.
    assert cases.with_fault(case, "stt.trailing_interim", 1, None) is None
    assert cases.with_fault(case, "tts.reconnect_delay", 1, None) is None
    assert cases.with_fault(case, "tts.drop_word_events", 1, 200_000) is not None

    # Shrink differences/applied round-trips mixed backend + provider faults cleanly.
    diffs = differences(case, c4)
    assert applied(case, diffs) == c4

    # unapplied checks provider.fault_injected events for provider faults.
    events_missing = _build_ledger(c4)
    missing = cases.unapplied(events_missing)
    assert any("stt.trailing_interim 1" in m for m in missing)
    assert any("tts.drop_word_events 1" in m for m in missing)
    assert any("turn.late_eou 1" in m for m in missing)

    events_applied = _build_ledger(
        c4,
        injected_faults=[
            ("stt.trailing_interim", 1, 150_000),
            ("tts.drop_word_events", 1, None),
            ("turn.late_eou", 1, 400_000),
        ],
    )
    assert cases.unapplied(events_applied) == []


def test_fault_profiles_and_provider_fault_search():
    case = _base_case()
    _vars, backend_faults = search.check_arguments(case, search.DEFAULT_VARIABLES, None)
    assert backend_faults == cases.FAULT_KINDS
    _vars, provider_faults = search.check_arguments(
        case, search.DEFAULT_VARIABLES, None, fault_profile="providers"
    )
    assert provider_faults == cases.PROVIDER_FAULT_KINDS
    _vars, all_faults = search.check_arguments(
        case, search.DEFAULT_VARIABLES, None, fault_profile="all"
    )
    assert all_faults == cases.ALL_FAULT_KINDS
    with pytest.raises(ValueError, match="unknown fault_profile"):
        search.check_arguments(case, search.DEFAULT_VARIABLES, None, fault_profile="bogus")

    seen_faults: set[str] = set()

    def run_fn(c: cases.Case) -> list[dict[str, Any]]:
        injected = [
            (f["of"], f["nth"], f["us"])
            for f in c["faults"]
            if f["of"] in cases.PROVIDER_FAULT_KINDS
        ]
        seen_faults.update(of for of, _, _ in injected)
        return _build_ledger(c, injected_faults=injected, word_timestamps=True)

    found = search.explore(case, run_fn, variables=(), fault_profile="providers", max_runs=20)
    assert {
        "stt.trailing_interim",
        "stt.revise",
        "tts.drop_word_events",
        "turn.late_eou",
    } <= seen_faults
    assert found.runs > 1

    # Standard cascade without word-timestamp alignment skips no-op tts.drop_word_events.
    seen_plain: set[str] = set()

    def run_plain(c: cases.Case) -> list[dict[str, Any]]:
        injected = [
            (f["of"], f["nth"], f["us"])
            for f in c["faults"]
            if f["of"] in cases.PROVIDER_FAULT_KINDS
        ]
        seen_plain.update(of for of, _, _ in injected)
        return _build_ledger(c, injected_faults=injected, word_timestamps=False)

    search.explore(case, run_plain, variables=(), fault_profile="providers", max_runs=20)
    assert "tts.drop_word_events" not in seen_plain


def test_metamorphic_noise_invariance_catches_pause_and_shrinks():
    case = _base_case()

    def run_with_pause_bug(c: cases.Case) -> list[dict[str, Any]]:
        has_noise_during_speech = any(
            s["transcript"] == "" and 2_200_000 <= s["start_us"] <= 3_500_000 for s in c["speeches"]
        )
        return _build_ledger(c, paused=has_noise_during_speech)

    report = metamorphic.metamorphic(
        case, run_with_pause_bug, relations=("noise-invariance",), max_runs=40
    )
    assert not report.passed
    assert report.predicates() == [Predicate("METAMORPHIC", "noise-invariance")]
    finding = report.failures[0]
    assert any("paused playout" in r for r in finding.reasons)
    assert finding.minimal is not None
    assert len(finding.minimal["speeches"]) == 2
    assert finding.windows

    # explore(..., metamorphic=True) surfaces the metamorphic failure directly.
    explored = search.explore(
        case, run_with_pause_bug, variables=(), faults=(), metamorphic=("noise-invariance",)
    )
    assert Predicate("METAMORPHIC", "noise-invariance") in explored.predicates()
    breaks = explored.breaks(windows=False)
    assert any(b.predicate == Predicate("METAMORPHIC", "noise-invariance") for b in breaks)


def test_report_lines_label_custom_expectations():
    case = _base_case()
    rule = expect("no-pause", expect.never(expect.event("playout.paused")))
    report = check(_build_ledger(case, paused=True), expect=[rule])
    assert any(
        re.fullmatch(r"expect\s+fail\s+Custom expectations", line) for line in report.lines()
    )
    with pytest.raises(ContractFailure, match=r"expect/no-pause \(Custom expectation\)"):
        report.assert_contracts()


def test_search_labels_custom_expectations_and_failing_metamorphic_relations(monkeypatch):
    case = _base_case()
    rule = expect("no-pause", expect.never(expect.event("playout.paused")))

    def run_with_pause_bug(candidate):
        return _build_ledger(
            candidate, paused=any(not s["transcript"] for s in candidate["speeches"])
        )

    explored = search.explore(
        case, run_with_pause_bug, variables=(), faults=(), expect=[rule], metamorphic=True
    )
    described = explored.describe()
    assert re.search(r"(?m)^ +expect +[\d ]+ +Custom expectations$", described)
    assert re.search(r"(?m)^ +METAMORPHIC +[\d ]+ +Metamorphic relations$", described)
    assert "expect/no-pause  in " in described
    assert "METAMORPHIC/noise-invariance  in " in described

    tallies = explored.by_contract()
    tallies["expect"]["pass"] = 10_000
    monkeypatch.setattr(explored, "by_contract", lambda: tallies)
    assert re.search(r"(?m)^ +expect +10000 ", explored.describe(found=[]))


def test_metamorphic_retry_idempotency_keyed_pass_and_fail():
    plain_case = _base_case(mode="plain")
    rep_plain = metamorphic.metamorphic(
        plain_case,
        lambda c: _build_ledger(c, mode="plain"),
        relations=("retry-idempotency",),
    )
    assert rep_plain.passed
    assert rep_plain.results[0].status == "not_applicable"

    keyed_case = _base_case(mode="keyed")

    # Buggy keyed retry duplicates commits on backend.timeout.
    def buggy_retry(c: cases.Case) -> list[dict[str, Any]]:
        has_timeout = any(f["of"] == "backend.timeout" for f in c["faults"])
        return _build_ledger(c, mode="keyed", commits=2 if has_timeout else 1)

    rep_fail = metamorphic.metamorphic(
        keyed_case, buggy_retry, relations=("retry-idempotency",), max_runs=30
    )
    assert not rep_fail.passed
    assert rep_fail.predicates() == [Predicate("METAMORPHIC", "retry-idempotency")]

    # Idempotent keyed retry keeps exactly 1 commit.
    rep_ok = metamorphic.metamorphic(
        keyed_case,
        lambda c: _build_ledger(c, mode="keyed", commits=1),
        relations=("retry-idempotency",),
    )
    assert rep_ok.passed
    assert rep_ok.results[0].status == "pass"


def test_diff_runs_discovers_and_shrinks_divergence_and_cli_ledger_diff(tmp_path, capsys):
    case = _base_case()
    # Add a second speech that does NOT diverge at 6.0s, only when moved into 2.0..3.5s.
    case["speeches"].append(
        {
            "start_us": 6_000_000,
            "end_us": 6_500_000,
            "transcript": "Wait.",
            "stt_delay_us": 100_000,
            "expects_reply": None,
            "backchannel": False,
            "retires": [],
        }
    )

    def run_a(c: cases.Case) -> list[dict[str, Any]]:
        early = any(
            s["transcript"] == "Wait." and 2_000_000 <= s["start_us"] <= 3_200_000
            for s in c["speeches"]
        )
        return _build_ledger(c, commits=2 if early else 1)

    def run_b(c: cases.Case) -> list[dict[str, Any]]:
        return _build_ledger(c, commits=1)

    result = diff.diff_runs(
        case,
        run_a,
        run_b,
        aspects=("effects",),
        variables=("speech.position",),
        max_runs=100,
    )
    assert result.diverged
    assert not result.original_diverged
    assert result.minimal_case is not None
    assert any(d.aspect == "effects" for d in result.differences)
    assert result.windows

    # CLI ledger-vs-ledger diff mode (exit 0 on identical, exit 1 on diverged).
    p_a = tmp_path / "a.jsonl"
    p_b = tmp_path / "b.jsonl"
    write_jsonl(_build_ledger(_base_case(), commits=2), p_a, normalized=True)
    write_jsonl(_build_ledger(_base_case(), commits=1), p_b, normalized=True)
    rc_same = cli.main(["diff", str(p_b), str(p_b), "--json"])
    assert rc_same == cli.OK
    same_json = json.loads(capsys.readouterr().out)
    assert not same_json["diverged"]

    rc_diff = cli.main(["diff", str(p_a), str(p_b), "--aspects", "effects,verdicts", "--json"])
    assert rc_diff == cli.BROKEN
    diff_json = json.loads(capsys.readouterr().out)
    assert diff_json["diverged"]
    assert any(d["aspect"] == "effects" for d in diff_json["differences"])

    # Spoken aspect detects differing playout text between two ledgers.
    spoken_a = _build_ledger(_base_case(), commits=1, spoken=["Your table is booked."])
    spoken_b = _build_ledger(_base_case(), commits=1, spoken=["Different words."])
    spoken_diffs = diff.compare_ledgers(spoken_a, spoken_b, aspects=("spoken",))
    assert any(d.aspect == "spoken" for d in spoken_diffs)

    # Sanity check: expect still composes cleanly with Predicate.parse.
    assert Predicate.parse("METAMORPHIC/noise-invariance") == Predicate(
        "METAMORPHIC", "noise-invariance"
    )
    assert expect.event("playout.paused") is not None
    assert copy.deepcopy(case) == case


def test_diff_probes_exact_transitions_unique_to_the_second_runner():
    case = _base_case()
    cut = 4_321_000

    def second(c):
        events = _build_ledger(c, commits=2 if c["hangup_us"] == cut else 1)
        ev = next(e for e in events if e["kind"] == "playout.started")
        delta = cut - ev["t_us"]
        for event in events[ev["seq"] :]:
            event["t_us"] += delta
            if event["kind"] == "playout.finished":
                event["data"]["words_completed_us"] = [
                    t + delta for t in event["data"]["words_completed_us"]
                ]
        return events

    results = []
    batches = []

    def mapped(fn, batch):
        batches.append(len(batch))
        return map(fn, batch)

    for each in (None, mapped):
        result = diff.diff_runs(
            case, _build_ledger, second, variables=("user.hangup",), each_a=each, each_b=each
        )
        assert result.diverged and not result.original_diverged
        assert result.minimal_case["hangup_us"] == cut and result.windows
        results.append(result.found_case)
    assert results[0] == results[1] and max(batches) > 1


def test_diff_random_draws_reproducible_combinations():
    case = _base_case()

    def second(c):
        return _build_ledger(c, commits=2 if len(c["faults"]) > 1 else 1)

    options = {"variables": (), "fault_profile": "all", "shrink": False}
    assert not diff.diff_runs(case, _build_ledger, second, **options).diverged
    for each in (None, map):
        result = diff.diff_runs(
            case, _build_ledger, second, random=15, each_a=each, each_b=each, **options
        )
        assert result.diverged and len(result.found_case["faults"]) > 1
    with pytest.raises(ValueError, match="random"):
        diff.diff_runs(case, _build_ledger, second, random=-1)
