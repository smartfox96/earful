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


def test_piece7_core_and_checker_defects(monkeypatch):
    import os
    import time

    from earful.core.ledger import SCHEMA
    from earful.core.unicode import has_transcript
    from earful.scripted.clock import run_virtual
    from earful.scripted.entrypoint import await_ready, call_guarded
    from earful.scripted.env import VirtualEnv
    from earful.scripted.parties.voice import letters

    # 1. Fixed Unicode 15.1 alnum ranges across Python versions (0x088E added in Unicode 14/15).
    assert letters("\u088e") == 1
    assert letters("...") == 1
    assert has_transcript("\u088e")
    assert not has_transcript("\u200b")

    # 2. VirtualEnv overwrites preset shell API keys instead of leaking them.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-secret")
    with VirtualEnv():
        assert os.environ["OPENAI_API_KEY"] != "sk-real-secret"
    assert os.environ["OPENAI_API_KEY"] == "sk-real-secret"

    # 3. when() rejects zero-arg conditions.
    with pytest.raises(TypeError, match="one Context argument"):
        ScriptedModel().when(lambda: True, say="No.")

    # 4. sleep(1) after setup wall_read() calls still measures >= 1.0 s on monotonic/perf_counter.
    async def _measure_sleep() -> tuple[float, float]:
        for _ in range(31):
            time.time()
            time.perf_counter()
        m0, p0 = time.monotonic(), time.perf_counter()
        await asyncio.sleep(1.0)
        return time.monotonic() - m0, time.perf_counter() - p0

    dm, dp = run_virtual(_measure_sleep)
    assert dm >= 1.0 and dp >= 1.0

    # 5. mark_context summary replacing a spoken reply does not fail M1/rule 2.
    events = read_jsonl(GOLDEN)
    events[0]["data"]["scenario"]["context_policy"] = ContextPolicy(
        allow_synthetic_turns=True
    ).to_json()
    for ev in events:
        if ev["kind"] == "history.final":
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant":
                    item["parts"] = []
                    item["text"] = "Agent summarized earlier reply."
                    item["context_op"] = "summary"
    rep = check(_rehash(events))
    assert rep.outcome("M1") == PASS and rep.outcome("M2") == PASS
    assert "M1/rule 2" not in rep.broken()

    # 6. L1 silenced_by_a_tool does not fire when the next user turn starts before silence.
    g0 = copy.deepcopy(events[0])
    gend = copy.deepcopy(events[-1])
    g0["data"]["scenario"]["speeches"] = [
        {
            "speech": 0,
            "start_us": 500_000,
            "end_us": 1_000_000,
            "transcript": "Hi",
            "stt_delay_us": 0,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        },
        {
            "speech": 1,
            "start_us": 2_000_000,
            "end_us": 2_500_000,
            "transcript": "Wait",
            "stt_delay_us": 0,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        },
    ]
    g0["data"]["scenario"]["witnessed_tools"] = ["quiet_tool"]

    def _ev(t_us: int, source: str, kind: str, **data: object) -> dict:
        return {
            "schema": SCHEMA,
            "run": g0["run"],
            "seq": 0,
            "t_us": t_us,
            "source": source,
            "kind": kind,
            "data": data,
        }

    usage = {"input_tokens": 1, "output_tokens": 1}
    tool_events = [
        copy.deepcopy(g0),
        _ev(0, "world", "user.origin", by="microphone"),
        _ev(550_000, "world", "user.vad_start", speech=0),
        _ev(1_000_000, "world", "user.transcript_final", speech=0, text="Hi"),
        _ev(1_500_000, "world", "user.vad_end", speech=0),
        _ev(
            1_500_000,
            "llm",
            "llm.request",
            agent="A",
            call=1,
            handle=1,
            step=1,
            items=[
                {
                    "type": "message",
                    "id": "u0",
                    "role": "user",
                    "text": "Hi",
                    "interrupted": False,
                    "speeches": [0],
                }
            ],
        ),
        _ev(
            1_500_000,
            "llm",
            "llm.response",
            call=1,
            text="",
            tool_calls=[{"call_id": "c1", "name": "quiet_tool", "arguments": "{}"}],
            claims=[],
            ttft_us=0,
            duration_us=0,
            usage=usage,
        ),
        _ev(
            1_600_000,
            "world",
            "tool.called",
            tool=1,
            name="quiet_tool",
            call_id="c1",
            arguments={},
        ),
        _ev(2_050_000, "world", "user.vad_start", speech=1),
        _ev(2_500_000, "world", "user.transcript_final", speech=1, text="Wait"),
        _ev(
            2_800_000,
            "world",
            "tool.returned",
            tool=1,
            name="quiet_tool",
            output=None,
            text="COMPLETED",
            expects_reply=False,
        ),
        _ev(3_000_000, "world", "user.vad_end", speech=1),
        _ev(
            3_100_000,
            "llm",
            "llm.request",
            agent="A",
            call=2,
            handle=2,
            step=1,
            items=[
                {
                    "type": "message",
                    "id": "u0",
                    "role": "user",
                    "text": "Hi",
                    "interrupted": False,
                    "speeches": [0],
                },
                {
                    "type": "function_call",
                    "id": "fc1",
                    "call_id": "c1",
                    "name": "quiet_tool",
                    "arguments": "{}",
                },
                {
                    "type": "function_call_output",
                    "id": "fo1",
                    "call_id": "c1",
                    "name": "quiet_tool",
                    "output": "COMPLETED",
                    "is_error": False,
                },
                {
                    "type": "message",
                    "id": "u1",
                    "role": "user",
                    "text": "Wait",
                    "interrupted": False,
                    "speeches": [1],
                },
            ],
        ),
        _ev(
            3_100_000,
            "llm",
            "llm.response",
            call=2,
            text="Okay.",
            tool_calls=[],
            claims=[],
            ttft_us=0,
            duration_us=0,
            usage=usage,
        ),
        _ev(
            3_200_000,
            "harness",
            "history.final",
            read_from="AgentSession.history",
            items=[
                {
                    "type": "message",
                    "id": "u0",
                    "role": "user",
                    "text": "Hi",
                    "interrupted": False,
                    "speeches": [0],
                },
                {
                    "type": "function_call",
                    "id": "fc1",
                    "call_id": "c1",
                    "name": "quiet_tool",
                    "arguments": "{}",
                },
                {
                    "type": "function_call_output",
                    "id": "fo1",
                    "call_id": "c1",
                    "name": "quiet_tool",
                    "output": "COMPLETED",
                    "is_error": False,
                },
                {
                    "type": "message",
                    "id": "u1",
                    "role": "user",
                    "text": "Wait",
                    "interrupted": False,
                    "speeches": [1],
                },
            ],
        ),
        {**copy.deepcopy(gend), "t_us": 4_000_000},
    ]
    assert schema.validate(_rehash(tool_events)) == []
    l1_verdicts = check(tool_events).results["L1"].verdicts
    assert "silenced_by_a_tool" not in l1_verdicts[0].flags

    # 7. noise_diverges ignores virtual clock timestamps inside effect payloads.
    base_fx = read_jsonl(GOLDEN)
    noisy_fx = read_jsonl(GOLDEN)
    for ev_list, ts in ((base_fx, "2023-11-14T22:13:21Z"), (noisy_fx, "2023-11-14T22:13:23Z")):
        ev_list.insert(
            -1,
            {
                "schema": SCHEMA,
                "run": ev_list[0]["run"],
                "seq": 0,
                "t_us": ev_list[-1]["t_us"] - 10,
                "source": "backend",
                "kind": "effect.requested",
                "data": {
                    "request": 1,
                    "intent": "log",
                    "payload": {"at": ts, "epoch": 1700000001.5, "ok": True},
                    "idempotency_key": "k1",
                },
            },
        )
        ev_list.insert(
            -1,
            {
                "schema": SCHEMA,
                "run": ev_list[0]["run"],
                "seq": 0,
                "t_us": ev_list[-1]["t_us"] - 5,
                "source": "backend",
                "kind": "effect.committed",
                "data": {"request": 1, "intent": "log"},
            },
        )
        _rehash(ev_list)
    assert noise_diverges(base_fx, noisy_fx) == []

    # 8. D13: finished tool while a parallel sibling is still running is tolerated on intermediate
    # llm.request.
    p0 = copy.deepcopy(g0)
    p0["data"]["scenario"]["speeches"] = [
        {
            "speech": 0,
            "start_us": 500_000,
            "end_us": 1_000_000,
            "transcript": "Both",
            "stt_delay_us": 0,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        },
        {
            "speech": 1,
            "start_us": 1_800_000,
            "end_us": 2_300_000,
            "transcript": "Hurry",
            "stt_delay_us": 0,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        },
    ]
    p0["data"]["scenario"]["witnessed_tools"] = ["fast_tool", "slow_tool"]
    parallel_events = [
        p0,
        _ev(0, "world", "user.origin", by="microphone"),
        _ev(550_000, "world", "user.vad_start", speech=0),
        _ev(1_000_000, "world", "user.transcript_final", speech=0, text="Both"),
        _ev(1_500_000, "world", "user.vad_end", speech=0),
        _ev(
            1_500_000,
            "llm",
            "llm.request",
            agent="A",
            call=1,
            handle=1,
            step=1,
            items=[
                {
                    "type": "message",
                    "id": "u0",
                    "role": "user",
                    "text": "Both",
                    "interrupted": False,
                    "speeches": [0],
                }
            ],
        ),
        _ev(
            1_500_000,
            "llm",
            "llm.response",
            call=1,
            text="",
            tool_calls=[
                {"call_id": "fast", "name": "fast_tool", "arguments": "{}"},
                {"call_id": "slow", "name": "slow_tool", "arguments": "{}"},
            ],
            claims=[],
            ttft_us=0,
            duration_us=0,
            usage=usage,
        ),
        _ev(
            1_550_000,
            "world",
            "tool.called",
            tool=1,
            name="fast_tool",
            call_id="fast",
            arguments={},
        ),
        _ev(
            1_550_000,
            "world",
            "tool.called",
            tool=2,
            name="slow_tool",
            call_id="slow",
            arguments={},
        ),
        _ev(
            1_600_000,
            "world",
            "tool.returned",
            tool=1,
            name="fast_tool",
            output="fast",
            text="fast",
            expects_reply=True,
        ),
        _ev(1_850_000, "world", "user.vad_start", speech=1),
        _ev(2_300_000, "world", "user.transcript_final", speech=1, text="Hurry"),
        _ev(2_800_000, "world", "user.vad_end", speech=1),
        _ev(
            2_800_000,
            "llm",
            "llm.request",
            agent="A",
            call=2,
            handle=2,
            step=1,
            items=[
                {
                    "type": "message",
                    "id": "u0",
                    "role": "user",
                    "text": "Both",
                    "interrupted": False,
                    "speeches": [0],
                },
                {
                    "type": "message",
                    "id": "u1",
                    "role": "user",
                    "text": "Hurry",
                    "interrupted": False,
                    "speeches": [1],
                },
            ],
        ),
        _ev(
            2_800_000,
            "llm",
            "llm.response",
            call=2,
            text="Waiting.",
            tool_calls=[],
            claims=[],
            ttft_us=0,
            duration_us=0,
            usage=usage,
        ),
        _ev(
            3_200_000,
            "world",
            "tool.returned",
            tool=2,
            name="slow_tool",
            output="slow",
            text="slow",
            expects_reply=True,
        ),
        _ev(
            3_300_000,
            "harness",
            "history.final",
            read_from="AgentSession.history",
            items=[
                {
                    "type": "message",
                    "id": "u0",
                    "role": "user",
                    "text": "Both",
                    "interrupted": False,
                    "speeches": [0],
                },
                {
                    "type": "function_call",
                    "id": "fc1",
                    "call_id": "fast",
                    "name": "fast_tool",
                    "arguments": "{}",
                },
                {
                    "type": "function_call_output",
                    "id": "fo1",
                    "call_id": "fast",
                    "name": "fast_tool",
                    "output": "fast",
                    "is_error": False,
                },
                {
                    "type": "function_call",
                    "id": "fc2",
                    "call_id": "slow",
                    "name": "slow_tool",
                    "arguments": "{}",
                },
                {
                    "type": "function_call_output",
                    "id": "fo2",
                    "call_id": "slow",
                    "name": "slow_tool",
                    "output": "slow",
                    "is_error": False,
                },
                {
                    "type": "message",
                    "id": "u1",
                    "role": "user",
                    "text": "Hurry",
                    "interrupted": False,
                    "speeches": [1],
                },
            ],
        ),
        {**copy.deepcopy(gend), "t_us": 4_000_000},
    ]
    assert schema.validate(_rehash(parallel_events)) == []
    assert check(parallel_events).outcome("M2") == PASS

    # 9. Entrypoint sys.exit() converts to CaseRefused cleanly inside await_ready.
    async def _exits() -> None:
        raise SystemExit(2)

    async def _check_exit() -> None:
        task = asyncio.create_task(call_guarded(_exits))
        with pytest.raises(CaseRefused, match=r"sys\.exit\(2\)"):
            await await_ready(
                task,
                asyncio.Event(),
                timeout=1.0,
                not_called="not called",
                timed_out="timed out",
            )

    asyncio.run(_check_exit())
