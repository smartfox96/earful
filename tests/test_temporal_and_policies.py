"""Temporal trace algebra (earful.expect), redesigned L1, and ContextPolicy-governed M1/M2."""

from __future__ import annotations

import copy
from typing import Any

import pytest

import earful
from earful import (
    ContextPolicy,
    ExpectationPredicate,
    check,
    context_op,
    expect,
    mark_context,
)
from earful.core.checker import FAIL, PASS, UNOBSERVABLE
from earful.core.context_policy import active_marks, context_op_of
from earful.core.ledger import WITNESSES, Ledger, run_id
from earful.core.schema import validate
from earful.core.search import explore
from earful.core.shrink import shrink


def _seal(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run = run_id(events[0]["data"])
    for idx, event in enumerate(events):
        event["seq"] = idx
        event["run"] = run
    return events


def _base_ledger(
    *,
    context_policy: ContextPolicy | None = None,
    speeches: list[tuple[int, int, str]] | None = None,
    assistant_replies: list[str] | None = None,
    committed: bool = True,
    stalled: bool = False,
    stall_us: int = 5_000_000,
    extra_fw: list[tuple[int, str, dict[str, Any]]] | None = None,
    inject_on_last_request: list[dict[str, Any]] | None = None,
    drop_speech_indices_on_last: set[int] | None = None,
    drop_replies_on_last: set[int] | None = None,
    corrupt_user_text_on_last: dict[int, str] | None = None,
    corrupt_reply_text_on_last: dict[int, str] | None = None,
    strip_lineage_on_last: bool = False,
    mark_last_items_reason: str | None = None,
    direct_utterance_no_llm: bool = False,
) -> list[dict[str, Any]]:
    """Build a valid multi-turn earful.ledger/2 ledger in memory without any framework."""
    sp_defs = speeches or [
        (500_000, 1_500_000, "First turn hello."),
        (4_000_000, 5_000_000, "Second turn please."),
    ]
    replies = assistant_replies or [f"Reply number {i + 1} here." for i in range(len(sp_defs))]
    t = 0
    ledger = Ledger(lambda: t)
    scenario: dict[str, Any] = {
        "speeches": [
            {
                "speech": i,
                "start_us": start,
                "end_us": end,
                "transcript": text,
                "stt_delay_us": 200_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
            for i, (start, end, text) in enumerate(sp_defs)
        ],
        "hangup_us": None,
        "intents": [{"intent": "book-table", "tools": ["book"], "authorized": 1}],
        "witnessed_tools": ["book"],
        "delays": [],
        "faults": [],
        "session": {
            "min_interruption_duration_us": 500_000,
            "false_interruption_timeout_us": 2_000_000,
            "min_endpointing_delay_us": 500_000,
            "max_endpointing_delay_us": 3_000_000,
            "turn_end_delay_us": 500_000,
            "turn_detection": None,
            "extra_options": {},
        },
        "providers": {
            "vad": {"min_speech_us": 50_000, "min_silence_us": 550_000},
            "tts": {"seconds_per_letter_us": 60_000, "ttfb_us": 200_000},
            "sink": {"can_pause": True},
            "backend": {"mode": "plain"},
        },
    }
    if context_policy is not None and not context_policy.is_default():
        scenario["context_policy"] = context_policy.to_json()

    ledger.append(
        "harness",
        "run.start",
        case="synthetic",
        seed=0,
        framework={"name": "stub", "version": "1.0"},
        witnesses=list(WITNESSES),
        clock="virtual",
        scenario=scenario,
        contracts={},
    )
    ledger.append("world", "user.origin", by="microphone")

    history_items: list[dict[str, Any]] = [
        {
            "type": "message",
            "id": "sys_0",
            "role": "system",
            "text": "You are a host.",
            "interrupted": False,
        }
    ]
    stamp_next = 1
    seg_next = 1
    call_next = 1
    utt_next = 1

    for i, (start, end, transcript) in enumerate(sp_defs):
        is_last = i == len(sp_defs) - 1
        t = max(t, start + 50_000)
        ledger.append("world", "user.vad_start", speech=i)
        t = max(t, end + 550_000)
        ledger.append("world", "user.vad_end", speech=i)
        t = max(t, end + 200_000)
        ledger.append("world", "user.transcript_final", speech=i, text=transcript)

        user_msg: dict[str, Any] = {
            "type": "message",
            "id": f"usr_{i}",
            "role": "user",
            "text": transcript,
            "interrupted": False,
            "speeches": [i],
        }
        history_items.append(user_msg)

        if direct_utterance_no_llm:
            reply_text = replies[i]
            words = reply_text.split()
            stamps = list(range(stamp_next, stamp_next + len(words)))
            stamp_next += len(words)
            t += 200_000
            started = t
            t += 200_000
            ledger.append("sink", "playout.started", segment=seg_next, utterance=utt_next)
            t += 100_000
            ledger.append(
                "world",
                "tts.synthesized",
                utterance=utt_next,
                call=None,
                part=0,
                handle=i + 1,
                text=reply_text,
                stamps=stamps,
                word_samples=[7200] * len(words),
                sample_rate=24000,
                ttfb_us=200_000,
                started_us=started,
            )
            t += 300_000 * len(words)
            ledger.append(
                "sink",
                "playout.finished",
                segment=seg_next,
                utterances=[utt_next],
                audible=True,
                interrupted=False,
                words_played=stamps,
                word_cut=None,
                word_cut_samples=0,
                words_completed_us=[started + 250_000 + k * 50_000 for k in range(len(stamps))],
                text_played=reply_text,
                position_us=300_000 * len(words),
                pushed_us=300_000 * len(words),
            )
            assistant_msg: dict[str, Any] = {
                "type": "message",
                "id": f"asst_{i}",
                "role": "assistant",
                "text": reply_text,
                "interrupted": False,
                "parts": [{"call": None, "utterance": utt_next, "from": 0, "to": len(reply_text)}],
            }
            if committed:
                t += 10_000
                ledger.append("llm", "memory.committed", item=copy.deepcopy(assistant_msg))
            history_items.append(assistant_msg)
            seg_next += 1
            utt_next += 1
            continue

        req_items = copy.deepcopy(history_items)
        if is_last:
            if drop_speech_indices_on_last:
                req_items = [
                    it
                    for it in req_items
                    if not (
                        it.get("role") == "user"
                        and set(it.get("speeches", ())) & drop_speech_indices_on_last
                    )
                ]
            if drop_replies_on_last:
                req_items = [
                    it
                    for it in req_items
                    if not (
                        it.get("role") == "assistant"
                        and any(p.get("call") in drop_replies_on_last for p in it.get("parts", ()))
                    )
                ]
            if corrupt_user_text_on_last:
                for it in req_items:
                    if it.get("role") == "user":
                        for sp_idx, new_text in corrupt_user_text_on_last.items():
                            if sp_idx in it.get("speeches", ()):
                                it["text"] = new_text
            if corrupt_reply_text_on_last:
                for it in req_items:
                    if it.get("role") == "assistant":
                        for part in it.get("parts", ()):
                            if part.get("call") in corrupt_reply_text_on_last:
                                new_text = corrupt_reply_text_on_last[part["call"]]
                                it["text"] = new_text
                                part["from"] = 0
                                part["to"] = len(new_text)
            if strip_lineage_on_last:
                for it in req_items:
                    if it.get("role") == "user":
                        it["speeches"] = []
                    elif it.get("role") == "assistant":
                        it["parts"] = []
            if inject_on_last_request:
                req_items.extend(copy.deepcopy(inject_on_last_request))
            if mark_last_items_reason:
                for it in req_items:
                    if it.get("role") != "system":
                        it["context_op"] = mark_last_items_reason

        t += 100_000
        ledger.append(
            "llm",
            "llm.request",
            call=call_next,
            handle=i + 1,
            step=1,
            agent="Host",
            items=req_items,
        )
        if stalled and is_last:
            t += stall_us
            break
        reply_text = replies[i]
        t += 100_000
        ledger.append(
            "llm",
            "llm.response",
            call=call_next,
            text=reply_text,
            tool_calls=[],
            claims=[],
            ttft_us=100_000,
            duration_us=200_000,
        )
        words = reply_text.split()
        stamps = list(range(stamp_next, stamp_next + len(words)))
        stamp_next += len(words)
        started = t + 100_000
        t = started + 200_000
        ledger.append("sink", "playout.started", segment=seg_next, utterance=utt_next)
        t += 50_000
        ledger.append(
            "world",
            "tts.synthesized",
            utterance=utt_next,
            call=call_next,
            part=0,
            handle=i + 1,
            text=reply_text,
            stamps=stamps,
            word_samples=[7200] * len(words),
            sample_rate=24000,
            ttfb_us=200_000,
            started_us=started,
        )
        t += 300_000 * len(words)
        ledger.append(
            "sink",
            "playout.finished",
            segment=seg_next,
            utterances=[utt_next],
            audible=True,
            interrupted=False,
            words_played=stamps,
            word_cut=None,
            word_cut_samples=0,
            words_completed_us=[started + 250_000 + k * 50_000 for k in range(len(stamps))],
            text_played=reply_text,
            position_us=300_000 * len(words),
            pushed_us=300_000 * len(words),
        )
        asst_msg: dict[str, Any] = {
            "type": "message",
            "id": f"asst_{i}",
            "role": "assistant",
            "text": reply_text,
            "interrupted": False,
            "parts": [{"call": call_next, "utterance": None, "from": 0, "to": len(reply_text)}],
        }
        if committed:
            t += 10_000
            ledger.append("llm", "memory.committed", item=copy.deepcopy(asst_msg))
        history_items.append(asst_msg)
        call_next += 1
        seg_next += 1
        utt_next += 1

    if extra_fw:
        for fw_t, fw_kind, fw_data in extra_fw:
            t = max(t, fw_t)
            ledger.append("framework", fw_kind, **fw_data)

    t += 200_000
    ledger.append("harness", "history.final", read_from="stub", items=history_items)
    t += 50_000
    end_extra: dict[str, Any] = {}
    if stalled:
        end_extra = {"stalled": True, "stalled_reason": "agent stayed in thinking state"}
    ledger.append(
        "harness",
        "run.end",
        stamp_errors=0,
        executor_calls=0,
        underruns=0,
        harness_errors=[],
        framework_warnings=0,
        **end_extra,
    )
    return ledger.events


# --- 1. Temporal Trace Algebra (earful.expect) ---


def test_three_line_stuck_thinking_expectation():
    events = _base_ledger(
        extra_fw=[
            (9_000_000, "fw.agent_state_changed", {"old": "listening", "new": "thinking"}),
            (13_500_000, "fw.agent_state_changed", {"old": "thinking", "new": "listening"}),
        ]
    )
    leaves_thinking = earful.expect(
        "leaves thinking",
        expect.always(
            expect.agent_state("thinking") >> expect.within(2.0, ~expect.agent_state("thinking"))
        ),
    )
    verdict = leaves_thinking.evaluate(events)
    assert verdict.outcome == FAIL
    assert len(verdict.findings) == 1
    assert verdict.findings[0].rule == "leaves thinking"
    assert len(verdict.findings[0].seqs) == 2
    assert verdict.measures["max_delta_us"] == 4_500_000


def test_three_line_sub_threshold_sound_pause_expectation():
    events = _base_ledger()
    # Insert a spurious pause after vad_start while audible.
    play_idx = next(i for i, e in enumerate(events) if e["kind"] == "playout.started")
    pause_event = {
        **events[play_idx],
        "t_us": events[play_idx]["t_us"] + 10_000,
        "source": "sink",
        "kind": "playout.paused",
        "data": {"segment": 1, "played_us": 10_000},
    }
    resume_event = {
        **events[play_idx],
        "t_us": events[play_idx]["t_us"] + 20_000,
        "source": "sink",
        "kind": "playout.resumed",
        "data": {"segment": 1, "played_us": 10_000},
    }
    events.insert(play_idx + 1, pause_event)
    events.insert(play_idx + 2, resume_event)
    _seal(events)

    no_spurious_pause = earful.expect(
        "no pause on short noise",
        expect.never(
            expect.event("playout.paused")
            & expect.previously(expect.user_speech(phase="vad_start"))
        ),
    )
    report = check(events, expect=[no_spurious_pause])
    assert report.outcome("expect") == FAIL
    assert report.broken() == ["expect/no pause on short noise"]


def test_all_temporal_combinators_and_selectors():
    events = _base_ledger()
    assert validate(events) == []

    # before, eventually, previously, henceforth, holds_until, sink_audible, model_call, word_played
    good = [
        expect(
            "model before audio",
            expect.before(expect.model_call(call=1), expect.word_played(text="Reply")),
        ),
        expect("eventually audible", expect.eventually(expect.sink_audible())),
        expect(
            "speech gets model call within 2s",
            expect.always(expect.user_speech() >> expect.within(2.0, expect.model_call())),
        ),
        expect(
            "response follows request",
            expect.always(
                expect.model_call(phase="response")
                >> expect.previously(expect.model_call(phase="request"))
            ),
        ),
        expect(
            "stays silent after final history",
            expect.always(
                expect.event("history.final") >> expect.henceforth(~expect.sink_audible())
            ),
        ),
        expect(
            "audible until finished",
            expect.always(
                expect.event("playout.started", segment=1)
                >> expect.holds_until(
                    expect.sink_audible(),
                    expect.event("playout.finished", segment=1),
                    must_release=True,
                )
            ),
        ),
    ]
    report = check(events, expect=good)
    assert report.outcome("expect") == PASS
    assert report.broken() == []

    # Reversed precedence must fail with witness seqs.
    bad = expect(
        "audio before model",
        expect.before(expect.word_played(text="Reply"), expect.model_call(call=1)),
    )
    assert bad.evaluate(events).outcome == FAIL


def test_expectation_predicate_integrates_with_explore_and_shrink():
    """Custom ExpectationPredicate works like built-in predicates in explore() and shrink()."""
    start_case: dict[str, Any] = {
        "schema": "earful.case/1",
        "scenario": "synthetic:timing",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Hello.",
                "stt_delay_us": 200_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            {
                "start_us": 4_000_000,
                "end_us": 5_000_000,
                "transcript": "Second.",
                "stt_delay_us": 200_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [],
        "contracts": {},
        "settings": {},
    }

    def runner(case_data: dict[str, Any]) -> list[dict[str, Any]]:
        sps = [(s["start_us"], s["end_us"], s["transcript"]) for s in case_data["speeches"]]
        # Trigger stuck-thinking whenever second speech starts before 3.0s.
        stuck = len(sps) >= 2 and sps[1][0] < 3_000_000
        extra = (
            [
                (
                    12_000_000,
                    "fw.agent_state_changed",
                    {"old": "listening", "new": "thinking"},
                ),
                (
                    16_000_000,
                    "fw.agent_state_changed",
                    {"old": "thinking", "new": "listening"},
                ),
            ]
            if stuck
            else []
        )
        return _base_ledger(speeches=sps, extra_fw=extra)

    exp = expect(
        "leaves thinking",
        expect.always(
            expect.agent_state("thinking") >> expect.within(1.5, ~expect.agent_state("thinking"))
        ),
    )
    pred = ExpectationPredicate(exp)
    assert str(pred) == "expect/leaves thinking"

    found = explore(start_case, runner, variables=("speech.position",), faults=(), expect=[exp])
    assert pred in found.predicates()
    failing_case = found.breaking(pred)[0].candidate.case

    reduced = shrink(failing_case, runner, pred, author=start_case, max_runs=80)
    assert pred.holds_events(runner(reduced.case))
    assert reduced.windows  # binary-searched the failure window cleanly


# --- 2. Redesigned L1 (Black-box liveness & stalled turns) ---


def test_l1_passes_for_direct_utterance_without_model_call():
    events = _base_ledger(direct_utterance_no_llm=True)
    assert validate(events) == []
    report = check(events)
    assert report.valid
    assert report.outcome("L1") == PASS


@pytest.mark.parametrize("stall_us", [5_000_000, 1_000_000])  # ends after the deadline, before it
def test_l1_fails_stalled_as_valid_run_not_invalid(stall_us):
    events = _base_ledger(stalled=True, stall_us=stall_us)
    assert validate(events) == []
    report = check(events)
    assert report.valid
    assert report.outcome("L1") == FAIL
    assert "L1/stalled" in report.broken()
    (turn,) = [v for v in report.results["L1"].verdicts if v.instance == {"speech": 1}]
    assert turn.outcome == FAIL
    assert [f.rule for f in turn.findings] == ["stalled"]


# --- 3. Adversarial Matrix for ContextPolicy-Governed M1/M2 ---


def test_system_rag_injection_passes_with_zero_config():
    rag = {
        "type": "message",
        "id": "rag_1",
        "role": "system",
        "text": "Retrieved doc: hours 5-10pm.",
        "interrupted": False,
    }
    events = _base_ledger(inject_on_last_request=[rag])
    assert validate(events) == []
    report = check(events)
    assert report.outcome("M2") == PASS
    assert report.outcome("M1") == PASS


def test_sliding_window_passes_when_declared_and_catches_interior_drop():
    speeches = [
        (500_000, 1_500_000, "Turn one."),
        (4_000_000, 5_000_000, "Turn two."),
        (8_000_000, 9_000_000, "Turn three."),
    ]
    # Valid sliding window dropping oldest turn (speech 0 + reply 1), keeping speeches 1 and 2.
    valid_events = _base_ledger(
        context_policy=ContextPolicy(window="sliding", min_kept_turns=1),
        speeches=speeches,
        drop_speech_indices_on_last={0},
        drop_replies_on_last={1},
    )
    assert validate(valid_events) == []
    valid_report = check(valid_events)
    assert valid_report.outcome("M1") == PASS
    assert valid_report.outcome("M2") == PASS

    # Broken framework dropping an interior turn (speech 1) while keeping speech 0 and speech 2!
    broken_events = _base_ledger(
        context_policy=ContextPolicy(window="sliding", min_kept_turns=1),
        speeches=speeches,
        drop_speech_indices_on_last={1},
    )
    broken_report = check(broken_events)
    assert broken_report.outcome("M2") == FAIL
    assert "M2/rule b" in broken_report.broken()


def test_redact_patterns_pass_when_valid_and_catch_framework_corruption():
    speeches = [
        (500_000, 1_500_000, "My SSN is 123-45-6789 please."),
        (4_000_000, 5_000_000, "Thanks."),
    ]
    policy = ContextPolicy(redact_patterns=((r"\d{3}-\d{2}-\d{4}", "[REDACTED]"),))

    valid = _base_ledger(
        context_policy=policy,
        speeches=speeches,
        corrupt_user_text_on_last={0: "My SSN is [REDACTED] please."},
    )
    assert check(valid).outcome("M2") == PASS

    # Redact + framework corruption on non-matching span MUST still FAIL!
    corrupted = _base_ledger(
        context_policy=policy,
        speeches=speeches,
        corrupt_user_text_on_last={0: "My SSN [REDACTED] corrupted."},
    )
    report = check(corrupted)
    assert report.outcome("M2") == FAIL
    assert "M2/rule a" in report.broken()


def test_undeclared_synthetic_turns_and_tools_yield_unobservable_not_false_pass_or_fail():
    # Undeclared synthetic user turn -> UNOBSERVABLE (undeclared-context-transform)
    fake_user = {
        "type": "message",
        "id": "fake_u",
        "role": "user",
        "text": "Retrieved FAQ entry.",
        "interrupted": False,
        "speeches": [],
    }
    res_u = check(_base_ledger(inject_on_last_request=[fake_user]))
    assert res_u.outcome("M2") == UNOBSERVABLE
    assert res_u.lost() == ["M2/undeclared-context-transform"]
    assert res_u.broken() == []
    # Declaring allow_synthetic_turns=True makes it PASS!
    res_u_ok = check(
        _base_ledger(
            context_policy=ContextPolicy(allow_synthetic_turns=True),
            inject_on_last_request=[fake_user],
        )
    )
    assert res_u_ok.outcome("M2") == PASS

    # Undeclared synthetic tool call + output -> UNOBSERVABLE (undeclared-context-transform)
    fake_tools = [
        {
            "type": "function_call",
            "id": "fc_syn",
            "name": "rag_lookup",
            "arguments": '{"q": "menu"}',
            "call_id": "syn_1",
        },
        {
            "type": "function_call_output",
            "id": "fco_syn",
            "name": "rag_lookup",
            "output": "Tomato soup.",
            "call_id": "syn_1",
            "is_error": False,
        },
    ]
    res_t = check(_base_ledger(inject_on_last_request=fake_tools))
    assert res_t.outcome("M2") == UNOBSERVABLE
    assert res_t.lost() == ["M2/undeclared-context-transform"]
    assert res_t.broken() == []
    # Declaring allow_synthetic_tools=True makes it PASS!
    res_t_ok = check(
        _base_ledger(
            context_policy=ContextPolicy(allow_synthetic_tools=True),
            inject_on_last_request=fake_tools,
        )
    )
    assert res_t_ok.outcome("M2") == PASS


def test_json_roundtrip_lineage_strip_vs_roundtrip_plus_drop():
    # Undeclared wholesale lineage-stripping replacement (all turns intact) -> UNOBSERVABLE
    stripped = _base_ledger(strip_lineage_on_last=True)
    report_stripped = check(stripped)
    assert report_stripped.outcome("M2") == UNOBSERVABLE
    assert "M2/undeclared-context-transform" in report_stripped.lost()

    # JSON roundtrip + framework drops speech 0 -> FAILS rule b (0 broken frameworks pass!)
    stripped_and_dropped = _base_ledger(strip_lineage_on_last=True, drop_speech_indices_on_last={0})
    report_broken = check(stripped_and_dropped)
    assert report_broken.outcome("M2") == FAIL
    assert "M2/rule b" in report_broken.broken()

    # Marked with earful.mark_context (context_op) and all turns intact -> PASS!
    marked = _base_ledger(strip_lineage_on_last=True, mark_last_items_reason="json_roundtrip")
    assert check(marked).outcome("M2") == PASS


def test_m1_rule_1_catches_non_prefix_corrupted_reply():
    events = _base_ledger(corrupt_reply_text_on_last={1: "Totally different words."})
    report = check(events)
    assert report.outcome("M1") == FAIL
    assert "M1/rule 1" in report.broken()


def test_mark_context_and_context_op_helpers():
    msg = {"role": "user", "content": "synthetic"}
    with active_marks():
        assert context_op_of(msg) is None
        returned = mark_context(msg, reason="rag")
        assert returned is msg
        assert context_op_of(msg) == "rag"
        other = {"role": "assistant", "content": "summary"}
        with context_op("compact"):
            assert context_op_of(other) == "compact"
        assert context_op_of(other) is None
    with pytest.raises(ValueError, match="nonempty"):
        mark_context(msg, reason="  ")


def test_m1_never_passes_on_lineage_stripped_truncated_reply():
    """Lineage-stripped and truncated assistant replies must not silently pass M1."""
    # Reproducer A: allow_synthetic_turns=True -> M1 must fail rule 2.
    events_synth = _base_ledger(
        context_policy=ContextPolicy(allow_synthetic_turns=True),
        assistant_replies=["Reply number 1 here.", "Final reply."],
    )
    for ev in events_synth:
        if ev["kind"] in ("llm.request", "history.final"):
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant" and item.get("text") == "Reply number 1 here.":
                    item["parts"] = []
                    item["text"] = "Reply"
    _seal(events_synth)
    assert validate(events_synth) == []
    rep_synth = check(events_synth)
    assert rep_synth.outcome("M1") == FAIL
    assert "M1/rule 2" in rep_synth.broken()

    # Reproducer B: strict ContextPolicy -> M1 reports UNOBSERVABLE (never PASS).
    events_strict = _base_ledger(assistant_replies=["Reply number 1 here.", "Final reply."])
    for ev in events_strict:
        if ev["kind"] in ("llm.request", "history.final"):
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant" and item.get("text") == "Reply number 1 here.":
                    item["parts"] = []
                    item["text"] = "Reply"
    _seal(events_strict)
    assert validate(events_strict) == []
    rep_strict = check(events_strict)
    assert rep_strict.outcome("M1") == UNOBSERVABLE
    assert "M1/undeclared-context-transform" in rep_strict.lost()

    # Explicit context_op on a truncated reply still fails M1 rule 2; full text passes.
    events_marked_trunc = copy.deepcopy(events_synth)
    for ev in events_marked_trunc:
        if ev["kind"] in ("llm.request", "history.final"):
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant" and item.get("text") == "Reply":
                    item["context_op"] = "replace"
    _seal(events_marked_trunc)
    assert check(events_marked_trunc).outcome("M1") == FAIL

    events_marked_full = copy.deepcopy(events_marked_trunc)
    for ev in events_marked_full:
        if ev["kind"] in ("llm.request", "history.final"):
            for item in ev["data"]["items"]:
                if item.get("role") == "assistant" and item.get("text") == "Reply":
                    item["text"] = "Reply number 1 here."
    _seal(events_marked_full)
    assert check(events_marked_full).outcome("M1") == PASS


def test_m2_no_substring_or_synthetic_masking_of_dropped_user_speech():
    """Unattributed synthetic user messages and substring matches never mask a dropped turn."""
    # Reproducer: Speech 0 = "Yes" dropped while synthetic user message contains "Yes".
    events = _base_ledger(
        speeches=[(500_000, 1_500_000, "Yes"), (4_000_000, 5_000_000, "Tell me more.")],
        assistant_replies=["Got it.", "More details."],
        context_policy=ContextPolicy(allow_synthetic_turns=True),
        drop_speech_indices_on_last={0},
        inject_on_last_request=[
            {
                "type": "message",
                "id": "synth_profile",
                "role": "user",
                "text": "Summary: Yes was mentioned in profile",
                "interrupted": False,
                "speeches": [],
            }
        ],
    )
    assert validate(events) == []
    report = check(events)
    assert report.outcome("M2") == FAIL
    assert "M2/rule b" in report.broken()

    # Even under strict policy, substring "art" inside "party" does not cover speech "art".
    strict_sub = _base_ledger(
        speeches=[(500_000, 1_500_000, "art"), (4_000_000, 5_000_000, "next turn")],
        assistant_replies=["One.", "Two."],
        drop_speech_indices_on_last={0},
        inject_on_last_request=[
            {
                "type": "message",
                "id": "stray_party",
                "role": "user",
                "text": "party",
                "interrupted": False,
                "speeches": [],
            }
        ],
    )
    assert validate(strict_sub) == []
    rep_sub = check(strict_sub)
    assert rep_sub.outcome("M2") == FAIL
    assert "M2/rule b" in rep_sub.broken()


def test_word_played_claim_requires_span_end_and_uses_exact_word_completion_time():
    """word_played(claim=...) fires only at ordered_stamps[last] and at words_completed_us[pos]."""
    # Part 1: Partial interrupted span ("Your" played of "Your table is booked.") must not fire.
    events_cut = _base_ledger(
        speeches=[(500_000, 1_500_000, "Book a table.")],
        assistant_replies=["Your table is booked."],
    )
    for ev in events_cut:
        if ev["kind"] == "llm.response" and ev["data"]["call"] == 1:
            ev["data"]["claims"] = [{"intent": "book-table", "first_word": 0, "last_word": 3}]
        elif ev["kind"] == "playout.finished" and ev["data"]["segment"] == 1:
            ev["data"]["interrupted"] = True
            ev["data"]["words_played"] = [ev["data"]["words_played"][0]]
            ev["data"]["words_completed_us"] = [ev["data"]["words_completed_us"][0]]
            ev["data"]["text_played"] = "Your"
    _seal(events_cut)
    exp_claim = expect(
        "claim requires commit",
        expect.always(
            expect.word_played(claim="book-table")
            >> expect.previously(expect.effect_committed("book-table"))
        ),
    )
    assert exp_claim.evaluate(events_cut).outcome == PASS

    # Part 2: Claim finishes playing at t=350ms, effect commits at t=1000ms, segment ends at 1350ms.
    events_skew = _base_ledger(
        speeches=[(500_000, 1_500_000, "Book a table.")],
        assistant_replies=["Booked. Thank you."],
    )
    fin_idx = next(i for i, e in enumerate(events_skew) if e["kind"] == "playout.finished")
    fin_t = events_skew[fin_idx]["t_us"]
    word0_t = fin_t - 1_000_000
    commit_t = fin_t - 350_000
    for ev in events_skew:
        if ev["kind"] == "llm.response" and ev["data"]["call"] == 1:
            ev["data"]["claims"] = [{"intent": "book", "first_word": 0, "last_word": 0}]
        elif ev["kind"] == "playout.finished" and ev["data"]["segment"] == 1:
            ev["data"]["words_completed_us"] = [word0_t, fin_t - 500_000, fin_t]
    commit_ev = {
        "seq": 0,
        "t_us": commit_t,
        "source": "backend",
        "kind": "effect.committed",
        "data": {
            "effect": "eff-1",
            "intent": "book",
            "key": "k1",
            "tool": 1,
            "payload": {},
        },
    }
    events_skew.insert(fin_idx, commit_ev)
    _seal(events_skew)
    claim_after_commit = expect(
        "claim only after commit",
        expect.always(
            expect.word_played(claim="book") >> expect.previously(expect.effect_committed("book"))
        ),
    )
    verdict_bad = claim_after_commit.evaluate(events_skew)
    assert verdict_bad.outcome == FAIL

    # Control: effect commits BEFORE word0_t -> PASS.
    events_ok = copy.deepcopy(events_skew)
    for ev in events_ok:
        if ev["kind"] == "effect.committed":
            ev["t_us"] = word0_t - 50_000
    _seal(events_ok)
    assert claim_after_commit.evaluate(events_ok).outcome == PASS


def test_compact_tool_outputs_rejects_unrelated_rewrites_and_accepts_prefixes_or_json_subsets():
    """compact_tool_outputs accepts prefix truncations or JSON subsets, never rewrites."""
    from earful.core.checker.m2_tools import _compact_matches

    expected_json = '{"reservation_id": "CONF-987654321", "notes": "window seat"}'
    assert _compact_matches('{"reservation_id": "CONF-987654321"}', expected_json)
    assert _compact_matches('{"reservation_id": "CONF-987..."}', expected_json)
    assert _compact_matches('{"reservation_id": "CONF-987...', expected_json)
    assert _compact_matches("Booking confirmed...", "Booking confirmed for 7pm")
    assert _compact_matches("Booking confirmed [truncated]", "Booking confirmed for 7pm")
    assert not _compact_matches('{"error": "failed"}', expected_json)
    assert not _compact_matches('{"reservation_id": "OTHER"}', expected_json)
    assert not _compact_matches("{}", expected_json)
    assert not _compact_matches("completely different", "Booking confirmed for 7pm")
