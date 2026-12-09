"""Regression tests for Piece 6 Batch 1 (wrong-verdict & wrong-search [E] slips)."""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path

import pytest

from earful import ContextPolicy, expect
from earful.core import bundle, diff, schema
from earful.core.backend import EffectBackend
from earful.core.checker import FAIL, PASS, check
from earful.core.checker.records import held_words, plain
from earful.core.ledger import Ledger, read_jsonl, run_id
from earful.core.metamorphic import noise_diverges
from earful.core.predicate import Predicate
from earful.core.search import CaseRefused, explore
from earful.core.search.random_search import sample_random_candidates
from earful.core.search.runner import evaluate
from earful.core.shrink import shrink
from earful.core.temporal_view import Trace
from earful.scripted.playbook import ScriptedModel

GOLDEN = Path(__file__).parent / "golden" / "lk-1.9.1.greeting.ledger.normalized.jsonl"
BOOK = Path(__file__).parent / "golden" / "lk-1.5.6.book_then_interrupt.ledger.normalized.jsonl"
KEPT = Path(__file__).parent / "bundles" / "lk-1.5.6.book_then_interrupt.A2-rule"


def test_v3_plain_and_held_words_handle_cjk_kana_and_thai_without_inserted_spaces():
    assert plain("こんにちは。 お元気ですか。") == "こんにちは。お元気ですか。"
    assert held_words(["こんにちは。", "お元気ですか。"], "こんにちは。 お元気ですか。") == (2, 0)
    assert held_words(["hello", "world"], "hello wo") == (1, 1)


def test_v4_playbook_refuses_whitespace_only_say():
    with pytest.raises(ValueError, match="whitespace-only"):
        ScriptedModel().otherwise(say="   ")


def _rehash(events: list[dict]) -> list[dict]:
    rid = run_id(events[0]["data"])
    for idx, ev in enumerate(events):
        ev["run"] = rid
        ev["seq"] = idx
    return events


def test_ck3_allow_synthetic_turns_still_fails_duplicate_delivered_user_turn():
    events = read_jsonl(GOLDEN)
    events[0]["data"]["scenario"]["context_policy"] = ContextPolicy(
        allow_synthetic_turns=True
    ).to_json()
    final = next(e for e in events if e["kind"] == "history.final")
    user_msg = next(i for i in final["data"]["items"] if i.get("role") == "user")
    # Append an uncorrelated duplicate of the delivered user turn.
    final["data"]["items"].append(
        {
            "type": "message",
            "id": "dup",
            "role": "user",
            "text": user_msg["text"],
            "interrupted": False,
            "speeches": [],
        }
    )
    report = check(_rehash(events))
    assert report.outcome("M2") == FAIL
    assert any(
        "repeats a delivered user turn" in f.detail
        for v in report.results["M2"].failures
        for f in v.findings
    )


def test_ck4_allow_synthetic_tools_excuses_unwitnessed_non_error_tool_result():
    events = read_jsonl(GOLDEN)
    events[0]["data"]["scenario"]["context_policy"] = ContextPolicy(
        allow_synthetic_tools=True
    ).to_json()
    final = next(e for e in events if e["kind"] == "history.final")
    final["data"]["items"].append(
        {
            "type": "function_call_output",
            "id": "syn-out",
            "call_id": "syn-call-1",
            "name": "synth_tool",
            "output": "ok",
            "is_error": False,
        }
    )
    report = check(_rehash(events))
    assert report.outcome("M2") == PASS


def test_ck6_realtime_truncated_without_call_or_utterance_is_skipped():
    events = read_jsonl(GOLDEN)
    end = events.pop()
    events.append(
        {
            "schema": "earful.ledger/2",
            "run": events[0]["run"],
            "seq": len(events),
            "t_us": end["t_us"],
            "source": "llm",
            "kind": "realtime.truncated",
            "data": {
                "item_id": "item_unmapped",
                "audio_end_ms": 1500,
                "call": None,
                "utterance": None,
            },
        }
    )
    end["seq"] = len(events)
    events.append(end)
    report = check(events)
    assert report.outcome("M1") == PASS


def test_ck9_context_policy_rejects_bad_regex_backreference():
    with pytest.raises(ValueError, match="invalid redact_patterns"):
        ContextPolicy(redact_patterns=((r"foo", r"\1"),))


def test_lc3_read_jsonl_handles_line_separators_reports_line_numbers_and_rejects_nan(tmp_path):
    good = tmp_path / "u2028.jsonl"
    good.write_text('{"text": "a\u2028b"}\n\n{"text": "ok"}\n', encoding="utf-8")
    assert read_jsonl(good) == [{"text": "a\u2028b"}, {"text": "ok"}]

    bad_nan = tmp_path / "nan.jsonl"
    bad_nan.write_text('{"ok": 1}\n{"bad": NaN}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2:"):
        read_jsonl(bad_nan)


def test_lc4_interim_transcript_validated_against_declared_speeches():
    events = read_jsonl(GOLDEN)
    origin_idx = next(i for i, e in enumerate(events) if e["kind"] == "user.origin")
    bad = copy.deepcopy(events)
    bad.insert(
        origin_idx,
        {
            "schema": "earful.ledger/2",
            "run": events[0]["run"],
            "seq": 0,
            "t_us": 0,
            "source": "world",
            "kind": "user.transcript_interim",
            "data": {"speech": 99, "text": "hello"},
        },
    )
    for i, ev in enumerate(bad):
        ev["seq"] = i
    errors = schema.validate(bad)
    assert any("speech 99 is not declared" in err for err in errors)
    assert any("comes before user.origin" in err for err in errors)


def test_lc5_schema_pattern_rejects_trailing_newline():
    events = read_jsonl(GOLDEN)
    events[0]["data"]["contracts"] = {"A2\n": {}}
    errors = schema.validate(events)
    assert errors


def test_lc6_cancelled_settle_in_flight_does_not_raise_invalid_state():
    async def run_probe() -> None:
        t = 0
        ledger = Ledger(lambda: t)
        ledger.append(
            "harness",
            "run.start",
            case="lc6",
            seed=0,
            framework={"name": "test", "version": "1.0"},
            witnesses=["world", "llm", "sink", "backend", "application", "framework", "harness"],
            clock="virtual",
            scenario={
                "speeches": [],
                "hangup_us": None,
                "intents": [],
                "witnessed_tools": [],
                "delays": [],
                "faults": [],
                "session": {
                    "min_interruption_duration_us": 0,
                    "false_interruption_timeout_us": None,
                    "min_endpointing_delay_us": 0,
                    "max_endpointing_delay_us": 0,
                    "turn_detection": None,
                    "extra_options": {},
                },
                "providers": {
                    "vad": {"min_speech_us": 0, "min_silence_us": 0},
                    "tts": {"seconds_per_letter_us": 0, "ttfb_us": 0},
                    "sink": {"can_pause": True},
                    "backend": {"mode": "plain"},
                },
            },
            contracts={},
        )
        backend = EffectBackend(ledger, latencies_us={1: 10_000})
        write_task = asyncio.create_task(backend.write("book", {}, key=None))
        await asyncio.sleep(0)
        settle_task = asyncio.create_task(backend.settle_in_flight())
        await asyncio.sleep(0)
        settle_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await settle_task
        assert await write_task == "R1"

    asyncio.run(run_probe())


def test_sr2_sr6_sr7_sr8_search_and_shrink_fixes():
    # SR2: TimeoutError / ConnectionError fail the search as error, not refused.
    for exc in (TimeoutError("timed out"), ConnectionError("reset")):
        out = evaluate(lambda _c, e=exc: (_ for _ in ()).throw(e), {"seed": 0})
        assert out.why_not == "error"
    out_ref = evaluate(lambda _c: (_ for _ in ()).throw(CaseRefused("bad")), {"seed": 0})
    assert out_ref.why_not == "refused"

    # SR8: explore rejects bad metamorphic relation or string before first run.
    ran = []
    with pytest.raises(ValueError, match="unknown metamorphic relations"):
        explore(
            {
                "schema": "earful.case/1",
                "scenario": "demo:fn",
                "seed": 0,
                "speeches": [],
                "hangup_us": None,
                "delays": [],
                "faults": [],
                "contracts": {},
                "settings": {},
            },
            lambda c: ran.append(c) or read_jsonl(GOLDEN),
            metamorphic="bogus",
        )
    assert ran == []

    # SR6: random search horizon is not capped by delay_limit_us for long conversations.
    events = read_jsonl(GOLDEN)
    events[-1]["t_us"] = 25_000_000
    base_case = {
        "schema": "earful.case/1",
        "scenario": "demo:fn",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Hello",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "contracts": {},
        "settings": {},
    }
    cands = sample_random_candidates(
        base_case,
        events,
        ("speech.position",),
        (),
        samples=30,
        wait_us=1_000_000,
        delay_limit_us=5_000_000,
    )
    assert any(c.case["speeches"][0]["start_us"] > 5_000_000 for c in cands)

    # SR7: shrink with max_runs=0 or 1 never crashes with "ddmin needs a failing start".
    bad_events = read_jsonl(BOOK)
    bad_case = copy.deepcopy(base_case)
    bad_case["speeches"].append(
        {
            "start_us": 2_000_000,
            "end_us": 3_000_000,
            "transcript": "Wait",
            "stt_delay_us": 0,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        }
    )
    shrunk = shrink(bad_case, lambda _c: bad_events, Predicate("A2", "rule"), max_runs=1)
    assert shrunk.case is not None


def test_td5_td6_td8_td10_td12_td13_td14_fixes(tmp_path):
    # TD5: memory aspect compares memory.committed["item"].
    a = read_jsonl(GOLDEN)
    b = read_jsonl(GOLDEN)
    item = {
        "type": "message",
        "id": "m1",
        "role": "assistant",
        "text": "Hi.",
        "interrupted": False,
        "parts": [],
    }
    b.insert(
        -1,
        {
            "schema": "earful.ledger/2",
            "run": b[0]["run"],
            "seq": 0,
            "t_us": b[-2]["t_us"],
            "source": "llm",
            "kind": "memory.committed",
            "data": {"item": item},
        },
    )
    for i, ev in enumerate(b):
        ev["seq"] = i
    diffs = diff.compare_ledgers(a, b, aspects=("memory",))
    assert any("memory.committed differs" in d.detail for d in diffs)

    # TD6: invalid ledger in compare_ledgers returns validity AspectDiff instead of KeyError.
    invalid = read_jsonl(GOLDEN)
    invalid[-1]["data"]["harness_errors"] = ["boom"]
    vdiffs = diff.compare_ledgers(a, invalid, aspects=("liveness",))
    assert vdiffs and vdiffs[0].aspect == "validity"

    # TD8: noise_diverges compares every contract, not only L1.
    reasons = noise_diverges(a, read_jsonl(BOOK))
    assert any("A2 failed under sub-threshold noise" in r for r in reasons)

    # TD10: Trace.matches keys by formula object (strong ref prevents id reuse).
    trace = Trace(a)
    f1 = expect.event("user.origin")
    assert len(trace.matches(f1)) == 1
    assert f1 in trace._index_cache

    # TD12: bundle reader accepts UTF-8 (not just ASCII).
    kept_copy = tmp_path / "utf8_bundle"
    import shutil

    shutil.copytree(KEPT, kept_copy)
    loaded = bundle.load(kept_copy)
    assert loaded.minimal is not None

    # TD13: replay captures raising single-ledger run instead of crashing.
    rep = bundle.replay(loaded, lambda _c: (_ for _ in ()).throw(RuntimeError("boom")), repeats=1)
    assert not rep.reproduced and not rep.clean and rep.invalid

    # TD14: never(a & eventually(b)) and always(a >> ~eventually(b)) agree on violation count.
    u = expect.event("user.vad_start")
    f = expect.event("user.transcript_final")
    c1 = len(expect.never(u & expect.eventually(f)).check(trace))
    c2 = len(expect.always(u >> ~expect.eventually(f)).check(trace))
    assert c1 == c2 == 1
