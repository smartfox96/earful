"""Focused regression tests for core, temporal, metamorphic, search, diff, and schema fixes."""

from __future__ import annotations

import asyncio
import copy
import datetime
import secrets
import types
import uuid
from collections.abc import Sequence
from typing import Any

import pytest

from earful import cli, expect
from earful.core import (
    bundle,
    crosscheck,
    diff,
    html,
    ledger,
    metamorphic,
    reduce,
    schema,
    search,
)
from earful.core import case as cases
from earful.core.checker import FAIL, PASS, check
from earful.core.ledger import WITNESSES, Ledger
from earful.core.predicate import ExpectationPredicate, Predicate
from earful.core.temporal_trace import Trace, model_call, user_speech, word_played
from earful.scripted.api import AdapterAPI
from earful.scripted.case import Case, Fault, check_case
from earful.scripted.clock import run_real
from earful.scripted.model import Reply
from earful.scripted.parties.realtime import ScriptedRealtimeServer
from earful.scripted.parties.realtime_wire import openai_item_to_ledger
from earful.scripted.timing import WorldOrigin
from earful.scripted.world import UserSpeech


def _sample_case(**overrides: Any) -> cases.Case:
    base: cases.Case = {
        "schema": cases.SCHEMA,
        "scenario": "tests.fake:scenario",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Book a table.",
                "stt_delay_us": 200_000,
                "expects_reply": None,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "settings": {"backend_mode": "keyed"},
        "contracts": {},
    }
    base.update(overrides)
    return base


def _minimal_ledger(
    *,
    min_int_us: int | None = 500_000,
    min_speech_us: int = 50_000,
    mode: str = "keyed",
    supplied_audio: bool = False,
    word_samples: list[int] | None = None,
    extra_events: Sequence[tuple[str, str, int, dict[str, Any]]] = (),
    scenario_extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    clock = [0]
    led = Ledger(lambda: clock[0])
    scenario: dict[str, Any] = {
        "speeches": [
            {
                "speech": 0,
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Book a table.",
                "stt_delay_us": 200_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "intents": [{"intent": "book", "tools": ["book"], "authorized": 1}],
        "effects": [],
        "delays": [],
        "faults": [],
        "witnessed_tools": ["book"],
        "session": {
            "min_interruption_duration_us": min_int_us if min_int_us is not None else 0,
            "false_interruption_timeout_us": None,
            "min_endpointing_delay_us": 500_000,
            "max_endpointing_delay_us": 3_000_000,
            "turn_end_delay_us": 500_000,
            "turn_detection": None,
            "extra_options": {},
        },
        "providers": {
            "vad": {"min_speech_us": min_speech_us, "min_silence_us": 500_000},
            "tts": {"seconds_per_letter_us": 60_000, "ttfb_us": 200_000},
            "sink": {"can_pause": True},
            "backend": {"mode": mode},
        },
        **(scenario_extra or {}),
    }
    led.append(
        "harness",
        "run.start",
        case="c",
        seed=0,
        framework={"name": "livekit-agents", "version": "1.9.0"},
        witnesses=list(WITNESSES),
        clock="virtual",
        scenario=scenario,
        contracts={},
    )
    led.append("world", "user.origin", by="microphone")
    clock[0] = 550_000
    led.append("world", "user.vad_start", speech=0)
    clock[0] = 1_700_000
    led.append("world", "user.transcript_final", speech=0, text="Book a table.")
    clock[0] = 2_000_000
    led.append("world", "user.vad_end", speech=0)
    led.append(
        "llm",
        "llm.request",
        call=1,
        handle=1,
        step=1,
        agent="Concierge",
        items=[
            {
                "type": "message",
                "id": "m0",
                "role": "user",
                "text": "Book a table.",
                "interrupted": False,
                "speeches": [0],
            }
        ],
    )
    led.append(
        "llm",
        "llm.response",
        call=1,
        text="Booked.",
        tool_calls=[],
        claims=[],
        ttft_us=50_000,
        duration_us=100_000,
    )
    clock[0] = 2_250_000
    samples = [4800] if word_samples is None else word_samples
    led.append(
        "world",
        "tts.synthesized",
        utterance=1,
        call=1,
        part=0,
        handle=1,
        text="Booked.",
        words=["Booked."] if samples else [],
        stamps=[1] if samples else [],
        word_samples=samples,
        sample_rate=24_000,
        ttfb_us=200_000,
        started_us=2_050_000,
        **({"supplied_audio": True} if supplied_audio else {}),
    )
    led.append("sink", "playout.started", segment=1, utterance=1)
    clock[0] = 2_450_000
    led.append(
        "sink",
        "playout.finished",
        segment=1,
        utterances=[1],
        words_played=[1] if samples else [],
        words_completed_us=[2_450_000] if samples else [],
        word_cut=None,
        word_cut_samples=0,
        text_played="Booked." if samples else "",
        position_us=200_000 if samples else 0,
        pushed_us=200_000 if samples else 0,
        interrupted=False,
        audible=bool(samples),
    )
    for src, kind, t_us, data in extra_events:
        clock[0] = max(clock[0], t_us)
        led.append(src, kind, **data)
    led.append(
        "harness",
        "history.final",
        read_from="chat_ctx",
        items=[
            {
                "type": "message",
                "id": "m0",
                "role": "user",
                "text": "Book a table.",
                "interrupted": False,
                "speeches": [0],
            },
            {
                "type": "message",
                "id": "m1",
                "role": "assistant",
                "text": "Booked.",
                "interrupted": False,
                "parts": [{"call": 1, "utterance": None, "from": 0, "to": 7}],
            },
        ],
    )
    led.append(
        "harness",
        "run.end",
        stamp_errors=0,
        executor_calls=0,
        underruns=0,
        harness_errors=[],
        framework_warnings=0,
    )
    return led.events


def test_metamorphic_noise_duration_respects_zero_and_equal_min_speech():
    case = _sample_case()
    # min_interruption_duration_us == 0 must not become 500_000 (produces no noise candidates).
    events_zero = _minimal_ledger(min_int_us=0, min_speech_us=50_000)
    assert metamorphic._noise_candidates(case, events_zero) == []

    # Pipecat-like: min_int == min_speech == 200_000 -> noise duration strictly < 200_000.
    events_pc = _minimal_ledger(min_int_us=200_000, min_speech_us=200_000)
    cands = metamorphic._noise_candidates(case, events_pc)
    assert cands
    for cand in cands:
        noise = [s for s in cand["speeches"] if s["transcript"] == ""]
        assert len(noise) == 1
        dur = noise[0]["end_us"] - noise[0]["start_us"]
        assert 20_000 <= dur < 200_000


def test_metamorphic_max_runs_budget_accounts_for_existing_runner_runs():
    case = _sample_case()
    calls = 0

    def run_fn(c: cases.Case) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        return _minimal_ledger(min_int_us=500_000)

    runner = search.Runner(run_fn)
    # Spend 3 runs on runner before calling metamorphic with max_runs=2.
    for delta in (0, 10_000, 20_000):
        c = copy.deepcopy(case)
        c["speeches"][0]["start_us"] += delta
        c["speeches"][0]["end_us"] += delta
        runner.ledger(c)
    assert runner.runs == 3
    rep = metamorphic.metamorphic(case, runner, relations=("noise-invariance",), max_runs=2)
    assert rep.runs == 2
    assert runner.runs == 5


def test_temporal_causal_ordering_at_equal_t_us_and_selectors_and_always():
    # Effect committed at the exact same t_us as playout.finished, AFTER it in seq.
    events = _minimal_ledger(
        extra_events=[
            (
                "backend",
                "effect.committed",
                2_450_000,
                {"request": 1, "intent": "book", "key": "k1", "payload": {}},
            ),
        ]
    )
    trace = Trace(events)
    word_idx = next(i for i, e in enumerate(trace.events) if e["kind"] == "__word_played__")
    pf_idx = next(i for i, e in enumerate(trace.events) if e["kind"] == "playout.finished")
    eff_idx = next(i for i, e in enumerate(trace.events) if e["kind"] == "effect.committed")
    assert word_idx < pf_idx < eff_idx

    # model_call resolves agent on response and defaults phase to response when text is given.
    mc_resp = model_call(agent="Concierge", phase="response")
    assert len(trace.matches(mc_resp)) == 1
    assert "agent='Concierge'" in mc_resp.describe()

    mc_text = model_call(text="booked")
    assert len(trace.matches(mc_text)) == 1
    assert "phase='response'" in mc_text.describe()
    assert "text='booked'" in mc_text.describe()

    us = user_speech(0, transcript="table")
    assert "index=0" in us.describe() and "transcript='table'" in us.describe()
    wp = word_played(text="booked")
    assert "text='booked'" in wp.describe()

    # _Always._collect preserves distinct trigger failures even when both end at trace end.
    rule = expect.always(
        expect.event("user.vad_start") >> expect.eventually(expect.event("effect.failed"))
    )
    two_vad = _minimal_ledger(extra_events=[("world", "user.vad_start", 2_400_000, {"speech": 1})])
    failures = rule.check(Trace(two_vad))
    assert len(failures) == 2


def test_space_empty_word_samples_and_supplied_audio_ttfb_filtering():
    empty_words = _minimal_ledger(word_samples=[])
    tr = search.transitions(empty_words)
    assert tr and not any("playout.mid_word" in t.kinds for t in tr)

    supplied = _minimal_ledger(supplied_audio=True)
    assert search.delay_handles(supplied, ("tts.ttfb",)) == []
    supplied[0]["data"]["scenario"]["delays"] = [{"of": "tts.ttfb", "nth": 1, "us": 300_000}]
    unapp = cases.unapplied(supplied)
    assert any("tts.ttfb 1: the run made 0 utterance(s)" in line for line in unapp)

    agent_rt = _minimal_ledger(scenario_extra={"substituted": {"Concierge.realtime_model": "rt"}})
    specs = search.provider_fault_specs(_sample_case(), agent_rt, ("tts.drop_word_events",))
    assert specs == [("tts.drop_word_events", 1, 100_000)]


def test_l2_dynamic_allow_interruptions_and_m1_unmatched_realtime_truncation():
    # Dynamic app.config_changed disables allow_interruptions before speech 1.
    # Playout starts at 2_250_000 and finishes at 3_050_000 (past speech 1's interruption point).
    events = _minimal_ledger()
    events[0]["data"]["scenario"]["speeches"].append(
        {
            "speech": 1,
            "start_us": 2_300_000,
            "end_us": 3_100_000,
            "transcript": "Stop please.",
            "stt_delay_us": 100_000,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        }
    )
    # Splice config_changed + speech 1 vad_start before playout.finished, and vad_end after.
    pf_idx = next(i for i, e in enumerate(events) if e["kind"] == "playout.finished")
    events[pf_idx]["t_us"] = 3_050_000
    events[pf_idx]["data"]["words_completed_us"] = [3_050_000]
    run_id_val = events[0]["run"]
    prefix = events[:pf_idx]
    suffix = events[pf_idx:]
    injected = [
        {
            "schema": ledger.SCHEMA,
            "run": run_id_val,
            "seq": 0,
            "t_us": 2_270_000,
            "source": "application",
            "kind": "app.config_changed",
            "data": {"what": "options", "session": {"allow_interruptions": False}},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id_val,
            "seq": 0,
            "t_us": 2_300_000,
            "source": "world",
            "kind": "user.vad_start",
            "data": {"speech": 1},
        },
    ]
    vad_end = {
        "schema": ledger.SCHEMA,
        "run": run_id_val,
        "seq": 0,
        "t_us": 3_100_000,
        "source": "world",
        "kind": "user.vad_end",
        "data": {"speech": 1},
    }
    rebuilt = [*prefix, *injected, suffix[0], vad_end, *suffix[1:]]
    new_run = ledger.run_id(rebuilt[0]["data"])
    for idx, ev in enumerate(rebuilt):
        ev["run"] = new_run
        ev["seq"] = idx
        if idx > 0 and ev["t_us"] < rebuilt[idx - 1]["t_us"]:
            ev["t_us"] = rebuilt[idx - 1]["t_us"]
    report = check(rebuilt)
    assert not report.invalid, report.invalid
    l2 = report.results["L2"]
    assert l2.outcome != FAIL

    # Unmatched realtime.truncated (utterance 2 synthesized but never played) with nonzero
    # audio_end_ms must fail M1/rule 3.
    unplayed_utt = (
        "world",
        "tts.synthesized",
        2_500_000,
        {
            "utterance": 2,
            "call": 1,
            "part": 1,
            "handle": 1,
            "text": "Never played.",
            "words": ["Never", "played."],
            "stamps": [2, 3],
            "word_samples": [4800, 4800],
            "sample_rate": 24_000,
            "ttfb_us": 200_000,
            "started_us": 2_480_000,
        },
    )
    trunc_events = _minimal_ledger(
        extra_events=[
            unplayed_utt,
            (
                "llm",
                "realtime.truncated",
                2_550_000,
                {"item_id": "rt_msg_2", "audio_end_ms": 1500, "call": 1, "utterance": 2},
            ),
        ]
    )
    m1_report = check(trunc_events)
    assert not m1_report.invalid, m1_report.invalid
    m1 = m1_report.results["M1"]
    assert m1.outcome == FAIL
    assert any(f.rule == "rule 3" for v in m1.verdicts for f in v.findings)

    # Zero audio_end_ms on an unplayed utterance passes cleanly.
    trunc_zero = _minimal_ledger(
        extra_events=[
            unplayed_utt,
            (
                "llm",
                "realtime.truncated",
                2_550_000,
                {"item_id": "rt_msg_2", "audio_end_ms": 0, "call": 1, "utterance": 2},
            ),
        ]
    )
    m1_zero = check(trunc_zero).results["M1"]
    assert m1_zero.outcome == PASS


def test_reduce_window_marks_passes_inside_initially_blocked_range():
    # Moving speech 0 left by large step goes negative (blocked), but binary search finds
    # start_us = 250_000 which is valid and does NOT hold, so lo_end becomes "passes" and settles.
    author = _sample_case()
    found = copy.deepcopy(author)
    found["speeches"][0]["start_us"] = 400_000
    found["speeches"][0]["end_us"] = 1_400_000

    def holds(c: cases.Case) -> bool:
        return bool(c["speeches"]) and 300_000 <= c["speeches"][0]["start_us"] <= 450_000

    reduced = reduce.reduce_case(found, holds, author=author, max_runs=80)
    assert reduced.windows
    w = reduced.windows[0]
    assert w.lo_end == "passes" and w.hi_end == "passes"


def test_diff_validates_arguments_fault_profile_memory_and_cli_missing_file(capsys, tmp_path):
    case = _sample_case()
    with pytest.raises(ValueError, match="unknown variables"):
        diff.diff_runs(
            case, lambda c: _minimal_ledger(), lambda c: _minimal_ledger(), variables=("bad",)
        )
    with pytest.raises(ValueError, match="unknown fault_profile"):
        diff.diff_runs(
            case,
            lambda c: _minimal_ledger(),
            lambda c: _minimal_ledger(),
            fault_profile="bogus",
        )

    # Memory aspect catches calls on one side only and memory.committed differences.
    ev_a = _minimal_ledger()
    ev_b = _minimal_ledger(
        extra_events=[
            (
                "llm",
                "llm.request",
                2_400_000,
                {"call": 2, "handle": 2, "step": 1, "agent": None, "items": []},
            ),
            (
                "llm",
                "memory.committed",
                2_410_000,
                {
                    "item": {
                        "type": "message",
                        "id": "m1",
                        "role": "assistant",
                        "text": "Hi.",
                        "interrupted": False,
                        "parts": [],
                    }
                },
            ),
        ]
    )
    mem_diffs = diff.compare_ledgers(ev_a, ev_b, aspects=("memory",))
    details = [d.detail for d in mem_diffs]
    assert any("model call 2 present in B only" in d for d in details)
    assert any("memory.committed differs" in d for d in details)

    # CLI diff on nonexistent ledger paths produces a clean missing-file Refused error.
    missing = tmp_path / "does_not_exist.jsonl"
    status = cli.main(["diff", str(missing), str(tmp_path / "also_missing.jsonl")])
    err = capsys.readouterr().err
    assert status == cli.REFUSED
    assert f"cannot read {missing}: No such file or directory" in err


def test_schema_context_policy_substituted_html_fallback_fault_messages_and_bundle_refusal(
    tmp_path,
):
    assert ledger.SCHEMA_MINOR == 0
    valid = _minimal_ledger(
        scenario_extra={
            "context_policy": {"window": "sliding", "min_kept_turns": 2},
            "substituted": {"llm": "OpenAI", "tts": "Cartesia"},
        }
    )
    assert schema.validate(valid) == []

    bad_sub = _minimal_ledger(scenario_extra={"substituted": {"llm": 123}})
    assert schema.validate(bad_sub)

    # html.render degrades cleanly on ledgers where check() raises ValueError (e.g. bad regex).
    malformed = _minimal_ledger(
        scenario_extra={"context_policy": {"redact_patterns": [["[unclosed", "x"]]}}
    )
    page = html.render(malformed)
    assert "Not checked" in page and "b-unchecked" in page

    # Non-inverted fault messages for NO_TIMING_FAULTS vs timed faults.
    c = _sample_case(faults=[{"of": "llm.tool_only", "nth": 1, "us": 1000}])
    assert "takes no wait/delay" in cases.validate(c)[0]
    with pytest.raises(ValueError, match="takes no wait/delay"):
        check_case(Case(name="x", policy=lambda _ctx: None, faults=[Fault("tts.burst", 1, 0.5)]))
    with pytest.raises(ValueError, match="requires a wait/delay"):
        check_case(Case(name="x", policy=lambda _ctx: None, faults=[Fault("llm.stall", 1, None)]))

    for pred, reason in (
        (Predicate("CUSTOM", "rule"), "unknown bundle predicate"),
        (Predicate("METAMORPHIC", "bogus"), "unknown bundle predicate"),
        (Predicate("expect", "custom"), "no expectation supplied"),
        (
            ExpectationPredicate(
                expect("custom", expect.never(expect.event("run.end", seq=lambda _: True)))
            ),
            "Python callable matcher",
        ),
    ):
        with pytest.raises(ValueError, match=reason):
            bundle.capture(tmp_path / "b", _sample_case(), lambda _: _minimal_ledger(), pred)


def test_realtime_server_trailing_noise_segment_and_wire_filters():
    # Bug #2: trailing noise merged into the same VAD segment still triggers a response.
    async def _check_server() -> None:
        led = Ledger(lambda: 0, run="rt-seg")
        speeches = [
            UserSpeech(0.5, 1.0, "Hello there."),
            UserSpeech(1.2, 1.4, ""),  # within 500 ms vad_min_silence -> merges into segment 1
        ]
        server = ScriptedRealtimeServer(
            led,
            lambda _items: Reply(text="Hi!"),
            [],
            speeches,
            WorldOrigin(led),
            vad_min_speech_us=50_000,
            vad_min_silence_us=500_000,
        )
        assert server.on_final(0, "Hello there.") is False  # VAD hasn't ended yet
        assert server.on_vad_end(1) is True  # trailing noise speech 1 closes segment 1 -> triggers!
        assert server.on_vad_end(1) is False  # never double-triggers

    asyncio.run(_check_server())

    # Bug #4: openai_item_to_ledger sets is_error from failed_call_ids and drops Pipecat wrapper.
    err_item = openai_item_to_ledger(
        {"type": "function_call_output", "call_id": "call-fail", "output": "boom"},
        [],
        {},
        failed_call_ids={"call-fail"},
    )
    assert err_item is not None and err_item["is_error"] is True
    ok_item = openai_item_to_ledger(
        {"type": "function_call_output", "call_id": "call-ok", "output": "ok"},
        [],
        {},
        failed_call_ids={"call-fail"},
    )
    assert ok_item is not None and ok_item["is_error"] is False
    synthetic = openai_item_to_ledger(
        {
            "type": "message",
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": (
                        "This is a previously saved conversation.\n"
                        '[{"role":"user","content":"Hi"}]\n'
                        "This is the end of the previously saved conversation."
                    ),
                }
            ],
        },
        [],
        {},
    )
    assert synthetic is None


def test_run_real_seeded_entropy_crosscheck_timeout_and_named_filtering():
    import os

    # Bug #14a: run_real with seed produces deterministic uuid4/secrets while keeping real datetime,
    # isolated from os.urandom consumption.
    async def _sample(consume_urandom: bool = False) -> tuple[str, bytes, str, int]:
        if consume_urandom:
            os.urandom(32)
        return (
            str(uuid.uuid4()),
            secrets.token_bytes(8),
            secrets.token_hex(8),
            datetime.datetime.now().year,
        )

    a = run_real(_sample, timeout=5.0, seed=7)
    b = run_real(lambda: _sample(consume_urandom=True), timeout=5.0, seed=7)
    assert a[:3] == b[:3]
    assert a[3] >= 2024  # real wall clock, not WALL_CLOCK_EPOCH (2023)

    # Bug #14a: AdapterAPI.cross_check turns asyncio.TimeoutError into an unusable Comparison.
    virt_events = _minimal_ledger()

    class _FakeScenario:
        reference = None

        @classmethod
        def of(cls, src: Any) -> Any:
            return cls()

        def make(self) -> Any:
            return object()

    def _run_case(_case: Any, seed: int = 0, *, virtual: bool = True, require_valid: bool = True):
        if not virtual:
            raise asyncio.TimeoutError
        return types.SimpleNamespace(events=virt_events)

    api: AdapterAPI[Any, Any] = AdapterAPI(
        types.SimpleNamespace(Scenario=_FakeScenario),
        _run_case,
        lambda _d: virt_events,
    )
    checked = api.cross_check(object(), runs=2)
    assert checked.unusable and not checked.agrees
    assert len(checked.comparisons) == 2
    assert all("timed out" in c.unusable[0] for c in checked.comparisons)

    # Bug #14b: crosscheck._named keys provider/realtime/memory/app and filters no-op sink &
    # starvation playout.paused/resumed toggles while preserving command-triggered pauses.
    virt = _minimal_ledger()
    pf_idx = next(i for i, e in enumerate(virt) if e["kind"] == "playout.finished")
    run_id = virt[0]["run"]
    mid_events = [
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_300_000,
            "source": "world",
            "kind": "provider.fault_injected",
            "data": {"of": "tts.burst", "nth": 1, "us": None},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_350_000,
            "source": "llm",
            "kind": "realtime.truncated",
            "data": {"item_id": "item-1", "audio_end_ms": 100, "call": 1, "utterance": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_360_000,
            "source": "sink",
            "kind": "sink.pause",
            "data": {"segment": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_370_000,
            "source": "sink",
            "kind": "playout.paused",
            "data": {"segment": 1, "played_us": 100_000},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_380_000,
            "source": "sink",
            "kind": "sink.resume",
            "data": {"segment": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_390_000,
            "source": "sink",
            "kind": "playout.resumed",
            "data": {"segment": 1, "played_us": 100_000},
        },
    ]
    virt[pf_idx:pf_idx] = mid_events
    for idx, ev in enumerate(virt):
        ev["seq"] = idx

    real = copy.deepcopy(virt)
    real[0]["data"]["clock"] = "real"
    starvation_extras = [
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_260_000,
            "source": "sink",
            "kind": "sink.clear",
            "data": {"segment": None},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_270_000,
            "source": "sink",
            "kind": "playout.paused",
            "data": {"segment": 1, "played_us": 20_000},
        },
        {
            "schema": ledger.SCHEMA,
            "run": run_id,
            "seq": 0,
            "t_us": 2_280_000,
            "source": "sink",
            "kind": "playout.resumed",
            "data": {"segment": 1, "played_us": 20_000},
        },
    ]
    real[pf_idx:pf_idx] = starvation_extras
    real_run_id = ledger.run_id(real[0]["data"])
    for idx, ev in enumerate(real):
        ev["seq"] = idx
        ev["run"] = real_run_id
    named = crosscheck._named(virt)
    assert ("provider.fault_injected", "tts.burst", 1) in named
    assert ("realtime.truncated", "item-1", 1) in named
    assert ("playout.paused", 1, 1) in named  # command-triggered pause is preserved
    comp = crosscheck.compare(virt, real)
    assert comp.agrees, comp.differences


def test_diff_worker_labels_and_caches_its_default_without_running_it(monkeypatch):
    from io import StringIO
    from types import SimpleNamespace

    from earful import _diff_worker

    streams = SimpleNamespace(
        stdin=StringIO(), stdout=StringIO('{"ok":true,"id":1,"default":{"seed":7}}\n')
    )
    worker = _diff_worker.VenvWorker(
        "python-test", streams, StringIO(), {"name": "pipecat-ai", "version": "1.17.0"}
    )
    assert worker.label == "pipecat-ai 1.17.0"
    assert worker.default_case == worker.default_case == {"seed": 7}
    assert streams.stdin.getvalue().splitlines() == ['{"cmd":"default","id":1}']
    adapter = SimpleNamespace(
        scenario=SimpleNamespace(environment=lambda: {"pipecat-ai": "1.17.0"})
    )
    assert _diff_worker._framework_info(adapter) == {"name": "pipecat-ai", "version": "1.17.0"}
