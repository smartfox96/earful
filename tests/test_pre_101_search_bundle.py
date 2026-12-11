"""Regression tests for Workstream 2 pre-1.0.1 search, metamorphic, bundle, and HTML fixes."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from earful import expect
from earful.core import bundle, crosscheck, diff, html, schema
from earful.core import case as cases
from earful.core.fault_targets import fault_targets
from earful.core.metamorphic import _insert_noise, valid_noise_variant
from earful.core.predicate import ExpectationPredicate, Predicate
from earful.core.search import Candidate, Outcome, Runner, confirm_failures
from earful.core.search.coverage import Exploration
from earful.core.search.results import Tried
from earful.core.shrink import Shrunk, _retarget_fault_counts, shrink
from earful.core.shrink_diff import applied, differences
from earful.core.temporal import Expectation

GOLDENS = Path(__file__).parent / "golden"


def _load(name: str) -> list[dict[str, Any]]:
    path = GOLDENS / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _seal(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run = events[0]["run"]
    for i, ev in enumerate(events):
        ev["seq"] = i
        ev["run"] = run
    return events


def _base_case() -> cases.Case:
    return {
        "schema": cases.SCHEMA,
        "schema_minor": 0,
        "scenario": "demo:case",
        "seed": 1,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "First turn.",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            {
                "start_us": 4_000_000,
                "end_us": 5_000_000,
                "transcript": "Second turn.",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "settings": {},
        "contracts": {},
    }


def test_noise_separation_and_valid_noise_variant() -> None:
    events = _load("lk-1.5.7.barge_in_mid_word.ledger.normalized.jsonl")
    min_silence = events[0]["data"]["scenario"]["providers"]["vad"]["min_silence_us"]
    min_int = events[0]["data"]["scenario"]["session"]["min_interruption_duration_us"]
    case = _base_case()
    # Adjacent within min_silence_us is rejected by _insert_noise.
    assert _insert_noise(case, 1_500_000 + min_silence // 2, 100_000, min_silence) is None
    # Well separated noise is accepted and validates.
    ok = _insert_noise(case, 1_500_000 + min_silence + 100_000, 100_000, min_silence)
    assert ok is not None
    assert valid_noise_variant(ok, events)
    # Stretching noise above min_interruption_duration_us fails valid_noise_variant.
    stretched = copy.deepcopy(ok)
    noise = next(s for s in stretched["speeches"] if not s["transcript"])
    noise["end_us"] = noise["start_us"] + min_int + 10_000
    assert not valid_noise_variant(stretched, events)


def test_confirm_failures_checks_shrunk_case_and_preserves_metamorphic() -> None:
    root = _base_case()
    bad_shrunk = copy.deepcopy(root)
    bad_shrunk["seed"] = 99
    raw_cand = copy.deepcopy(root)
    raw_cand["seed"] = 42
    pred = Predicate.parse("A2/rule")
    meta = Predicate("METAMORPHIC", "noise-invariance")
    runner = Runner(lambda c: _load("lk-1.5.7.book_then_interrupt.ledger.normalized.jsonl"))
    exp = Exploration(
        case=root,
        original=Outcome(root, failures=(), outcomes={"A2": "pass"}),
        tried=[],
        impossible=[],
        offsets_us=(),
        runner=runner,
    )
    exp.tried.append(
        Tried(
            Candidate(raw_cand, None, None, [], base="base"),
            Outcome(
                raw_cand, failures=(pred, meta), outcomes={"A2": "fail", "METAMORPHIC": "fail"}
            ),
        )
    )
    exp.shrunk[pred] = Shrunk(case=bad_shrunk)

    # Fresh confirmation: bad_shrunk passes (clean), raw_cand fails (affected).
    clean_ev = _load("lk-1.5.7.reserve_table.ledger.normalized.jsonl")
    affected_ev = _load("lk-1.5.6.book_then_interrupt.ledger.normalized.jsonl")

    def confirm_run(c: cases.Case) -> list[dict[str, Any]]:
        return affected_ev if c["seed"] == 42 else clean_ev

    confirm_failures(exp, confirm_run)
    # Unconfirmed shrunk entry was popped; METAMORPHIC failure on raw_cand was preserved!
    assert pred not in exp.shrunk
    assert meta in exp.tried[0].outcome.failures
    assert pred in exp.tried[0].outcome.failures


def test_shrink_diff_preserves_applied_and_renumbers_speech_faults() -> None:
    author = _base_case()
    author["faults"] = [
        {"of": "backend.stall", "nth": 1, "us": None, "applied": True},
        {"of": "turn.late_eou", "nth": 2, "us": 500_000},
    ]
    found = copy.deepcopy(author)
    found["faults"][0]["applied"] = False
    diffs = differences(author, found)
    rebuilt = applied(author, diffs)
    assert rebuilt["faults"][0]["applied"] is False

    # Dropping speech 0 renumbers untouched author speech fault #2 -> #1.
    dropped = copy.deepcopy(author)
    dropped["speeches"].pop(0)
    drop_diff = [d for d in differences(author, dropped) if d.target == ("speech", 0, "dropped")]
    res = applied(author, drop_diff)
    eou = [f for f in res["faults"] if f["of"] == "turn.late_eou"]
    assert len(eou) == 1 and eou[0]["nth"] == 1


def test_retarget_fault_counts_only_retargets_backend_latency_and_merges() -> None:
    case = _base_case()
    case["faults"] = [{"of": "llm.stall", "nth": 2, "us": 500_000}]
    case["delays"] = [{"of": "backend.latency", "nth": 2, "us": 300_000}]
    res = _retarget_fault_counts(case, lambda c: True, lambda: False)
    assert res is not None
    retargeted, _ = res
    # Non-backend fault llm.stall must NOT retarget backend.latency #2.
    assert retargeted["delays"] == [{"of": "backend.latency", "nth": 2, "us": 300_000}]

    # Backend fault merges into existing backend.latency #1 instead of duplicating.
    case2 = _base_case()
    case2["faults"] = [{"of": "backend.timeout", "nth": 2, "us": 500_000}]
    case2["delays"] = [
        {"of": "backend.latency", "nth": 1, "us": 100_000},
        {"of": "backend.latency", "nth": 2, "us": 400_000},
    ]
    res2 = _retarget_fault_counts(case2, lambda c: True, lambda: False)
    assert res2 is not None
    retargeted2, _ = res2
    assert retargeted2["delays"] == [{"of": "backend.latency", "nth": 1, "us": 400_000}]


def test_shrink_attaches_expectation_to_existing_runner() -> None:
    events = _load("lk-1.5.7.book_then_interrupt.ledger.normalized.jsonl")
    tool_name = next(e["data"]["name"] for e in events if e["kind"] == "tool.called")
    exp = Expectation("never_calls_book", expect.always(~expect.tool_call(tool_name)))
    existing_runner = Runner(lambda _c: events)
    shrunk = shrink(_base_case(), existing_runner, ExpectationPredicate(exp), max_runs=5)
    assert shrunk.runs >= 1


def test_crosscheck_unusable_before_header_indexing_and_fault_targets() -> None:
    virtual = _load("lk-1.5.7.book_then_interrupt.ledger.normalized.jsonl")
    # Malformed real-clock ledger missing 'case' / 'scenario' returns unusable instead of KeyError.
    malformed = [
        {
            "schema": "earful.ledger/2",
            "seq": 0,
            "t_us": 0,
            "run": "run-malformed",
            "source": "harness",
            "kind": "run.start",
            "data": {"clock": "real"},
        }
    ]
    comp = crosscheck.compare(virtual, malformed)
    assert comp.unusable

    # fault_targets reads url (not path) on http.requested and uses has_transcript for (noise).
    ev = _load("pc-1.17.0.http_keyed_retry.ledger.normalized.jsonl")
    ev[0]["data"]["scenario"]["faults"] = [
        {"of": "http.connection_reset", "nth": 1, "us": None},
        {"of": "turn.late_eou", "nth": 1, "us": 200_000},
    ]
    ev[0]["data"]["scenario"]["speeches"][0]["transcript"] = "   "
    ev.insert(
        -1,
        {
            "schema": ev[0]["schema"],
            "t_us": ev[-1]["t_us"],
            "source": "world",
            "kind": "provider.fault_injected",
            "data": {"of": "turn.late_eou", "nth": 1, "us": 200_000},
        },
    )
    targets = fault_targets(_seal(ev))
    assert any("http" in t.lower() and "https://" in t for t in targets)
    assert any("(noise)" in t for t in targets)


def test_ledger_rules_http_client_closed_and_retry_of() -> None:
    ev = _load("pc-1.17.0.http_keyed_retry.ledger.normalized.jsonl")
    # Invalid http.client_closed pointing to non-existent request 999.
    bad_closed = copy.deepcopy(ev)
    bad_closed.insert(
        -1,
        {
            "schema": ev[0]["schema"],
            "t_us": ev[-1]["t_us"],
            "source": "backend",
            "kind": "http.client_closed",
            "data": {"request": 999},
        },
    )
    errs = schema.validate(_seal(bad_closed))
    assert any("never requested" in e for e in errs)

    # Invalid retry_of pointing to self (retry_of == request).
    bad_retry = copy.deepcopy(ev)
    req1 = next(e for e in bad_retry if e["kind"] == "http.requested")
    req1["data"]["retry_of"] = req1["data"]["request"]
    errs2 = schema.validate(_seal(bad_retry))
    assert any("retry_of" in e for e in errs2)


def test_html_effect_badges_differences_fault_targets_http_closed_and_clipping() -> None:
    ev = _load("pc-1.17.0.http_keyed_retry.ledger.normalized.jsonl")
    tool_name = next(e["data"]["name"] for e in ev if e["kind"] == "tool.called")
    ev[0]["data"]["scenario"]["effects"] = [
        {
            "tool": tool_name,
            "intent": "book-table-1",
            "replaces_body": False,
            "target": "app:db.write",
        },
    ]
    ev.insert(
        -1,
        {
            "schema": ev[0]["schema"],
            "t_us": ev[-1]["t_us"],
            "source": "backend",
            "kind": "http.client_closed",
            "data": {"request": 1},
        },
    )
    # Add oversized payload to verify pre truncation.
    ev[0]["data"]["scenario"]["huge"] = "x" * 40_000
    manifest = {
        "predicate": {"contract": "A2", "rule": "rule"},
        "framework": {"name": "pipecat-ai", "version": "1.17.0"},
        "clock": "virtual",
        "original": {"hash": "a", "speeches": 1, "delays": 0, "faults": 1, "findings": ["f"]},
        "minimal": {
            "hash": "b",
            "speeches": 1,
            "delays": 0,
            "faults": 1,
            "findings": ["f"],
            "fault_targets": ["http.connection_reset 1: HTTP request 1"],
        },
        "reduction": {
            "runs": 5,
            "complete": True,
            "steps": ["step 1"],
            "differences": ["speech 'Book' moved to 1000000 us"],
            "fault_targets_changed": True,
        },
    }
    rendered = html.render(_seal(ev), manifest=manifest)
    assert "[write stand-in on target]" in rendered
    assert "[body replaced by one write]" not in rendered
    assert "<li>speech &#x27;Book&#x27; moved to 1000000 us</li>" in rendered
    assert "Fault targets (fault targets changed during reduction)" in rendered
    assert "http 1: client closed" in rendered
    assert "[truncated;" in rendered


def test_bundle_validate_rejects_boolean_as_integer_and_diff_rejects_none_on_shrink() -> None:
    manifest = {
        "schema": bundle.SCHEMA,
        "schema_minor": True,  # bool is NOT an int under IntegerValidator!
    }
    errs = bundle.validate(manifest)
    assert errs

    # diff_runs behavioral shrink rejects candidates where either side returns None.
    ev_a = _load("lk-1.5.7.reserve_table.ledger.normalized.jsonl")
    ev_b = _load("lk-1.5.6.book_then_interrupt.ledger.normalized.jsonl")

    def run_a(c: cases.Case) -> list[dict[str, Any]]:
        return ev_a

    def run_b(c: cases.Case) -> list[dict[str, Any]]:
        if len(c["speeches"]) < 2:
            raise RuntimeError("boom on shrunk")
        return ev_b

    res = diff.diff_runs(
        _base_case(), run_a, run_b, aspects=("verdicts",), shrink=True, max_runs=20
    )
    assert res.diverged
    assert res.minimal_case is not None
    assert len(res.minimal_case["speeches"]) == 2
