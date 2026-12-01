"""Ledger v2 format, refusal of v1 and unknown witnesses, unheard speech, and lineage checks."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

from earful.cli import REFUSED, main
from earful.core.checker import PASS, check
from earful.core.checker.memory import holds
from earful.core.checker.records import held_words, plain
from earful.core.ledger import SCHEMA, WITNESSES, Ledger, run_id, write_jsonl
from earful.core.schema import refused, validate


def _v2_ledger(
    *,
    speeches: list[dict[str, object]] | None = None,
    delivered: list[tuple[int, str]] | None = None,
    assistant_text: str = "Hello world.",
    remembered_text: str | None = None,
    interrupted: bool = False,
    parts_override: list[dict[str, object]] | None = None,
    multi_part: bool = False,
    unapplied: list[str] | None = None,
    effects: list[dict[str, object]] | None = None,
    intents: list[dict[str, object]] | None = None,
) -> list[dict[str, Any]]:
    """Build a minimal valid earful.ledger/2 ledger in memory without importing any framework."""
    t = 0
    ledger = Ledger(lambda: t)
    sp = speeches or [
        {
            "speech": 0,
            "start_us": 500_000,
            "end_us": 1_500_000,
            "transcript": "Hi there.",
            "stt_delay_us": 200_000,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        }
    ]
    scenario: dict[str, object] = {
        "speeches": sp,
        "hangup_us": None,
        "intents": intents or [],
        "witnessed_tools": [],
        "delays": [],
        "faults": [],
        "session": {
            "min_interruption_duration_us": 500_000,
            "false_interruption_timeout_us": None,
            "min_endpointing_delay_us": 500_000,
            "max_endpointing_delay_us": 3_000_000,
            "turn_detection": None,
            "extra_options": {},
        },
        "providers": {
            "vad": {"min_speech_us": 50_000, "min_silence_us": 500_000},
            "tts": {"seconds_per_letter_us": 60_000, "ttfb_us": 200_000},
            "sink": {"can_pause": False},
            "backend": {"mode": "plain"},
        },
    }
    if effects:
        scenario["effects"] = effects
    ledger.append(
        "harness",
        "run.start",
        case="v2-unit",
        seed=0,
        framework={"name": "stub", "version": "1.0"},
        witnesses=list(WITNESSES),
        clock="virtual",
        scenario=scenario,
        contracts={},
    )
    ledger.append("world", "user.origin", by="pipeline")
    deliv = delivered if delivered is not None else [(0, "Hi there.")]
    for idx, text in deliv:
        t = 1_700_000 + idx * 1_000_000
        ledger.append("world", "user.transcript_final", speech=idx, text=text)

    if deliv:
        t = 2_200_000
        user_item = {
            "type": "message",
            "id": "msg_1",
            "role": "user",
            "text": deliv[0][1],
            "interrupted": False,
            "speeches": [deliv[0][0]],
        }
        ledger.append(
            "llm",
            "llm.request",
            call=1,
            handle=1,
            step=1,
            agent="StubAgent",
            items=[user_item],
        )
        ledger.append(
            "llm",
            "llm.response",
            call=1,
            text=assistant_text,
            tool_calls=[],
            claims=[],
            ttft_us=100_000,
            duration_us=300_000,
        )
        words = assistant_text.split()
        if multi_part and len(words) >= 2:
            t = 2_600_000
            ledger.append(
                "world",
                "tts.synthesized",
                utterance=1,
                call=1,
                part=0,
                handle=1,
                text=words[0],
                stamps=[1],
                word_samples=[7200],
                sample_rate=24000,
                ttfb_us=200_000,
                started_us=2_300_000,
            )
            t = 2_900_000
            rest = words[1:]
            stamps = list(range(2, 2 + len(rest)))
            ledger.append(
                "world",
                "tts.synthesized",
                utterance=2,
                call=1,
                part=1,
                handle=1,
                text=" ".join(rest),
                stamps=stamps,
                word_samples=[7200] * len(rest),
                sample_rate=24000,
                ttfb_us=200_000,
                started_us=2_600_000,
            )
            t = 2_500_000
            ledger.events[-2]["t_us"] = 2_600_000
            t = 2_950_000
            ledger.append("sink", "playout.started", segment=1, utterance=1)
            t = 3_200_000
            all_stamps = [1, *stamps]
            ledger.append(
                "sink",
                "playout.finished",
                segment=1,
                utterances=[1, 2],
                audible=True,
                interrupted=False,
                words_played=all_stamps,
                word_cut=None,
                word_cut_samples=0,
                words_completed_us=[3_000_000 + i * 50_000 for i in range(len(all_stamps))],
                text_played=assistant_text,
                position_us=300_000 * len(all_stamps),
                pushed_us=300_000 * len(all_stamps),
            )
        else:
            stamps = list(range(1, 1 + len(words)))
            t = 2_500_000
            ledger.append("sink", "playout.started", segment=1, utterance=1)
            t = 2_600_000
            ledger.append(
                "world",
                "tts.synthesized",
                utterance=1,
                call=1,
                part=0,
                handle=1,
                text=assistant_text,
                stamps=stamps,
                word_samples=[7200] * len(words),
                sample_rate=24000,
                ttfb_us=200_000,
                started_us=2_300_000,
            )
            t = 2_900_000
            played = [] if interrupted else stamps
            cut = stamps[0] if interrupted else None
            ledger.append(
                "sink",
                "playout.finished",
                segment=1,
                utterances=[1],
                audible=True,
                interrupted=interrupted,
                words_played=played,
                word_cut=cut,
                word_cut_samples=2400 if interrupted else 0,
                words_completed_us=[2_800_000 + i * 10_000 for i in range(len(played))],
                text_played="" if interrupted else assistant_text,
                position_us=100_000,
                pushed_us=300_000 * len(words),
            )
        rem = assistant_text if remembered_text is None else remembered_text
        parts = (
            parts_override
            if parts_override is not None
            else [{"call": 1, "utterance": None, "from": 0, "to": len(rem)}]
        )
        t = 3_500_000
        ledger.append(
            "harness",
            "history.final",
            read_from="stub",
            items=[
                user_item,
                {
                    "type": "message",
                    "id": "msg_2",
                    "role": "assistant",
                    "text": rem,
                    "interrupted": interrupted,
                    "parts": parts,
                },
            ],
        )
    else:
        t = 3_500_000
        ledger.append("harness", "history.final", read_from="stub", items=[])

    t = 3_600_000
    end_extra: dict[str, object] = {}
    if unapplied:
        end_extra["unapplied"] = unapplied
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


def test_ledger_v2_validates_and_checks_cleanly():
    events = _v2_ledger()
    assert events[0]["schema"] == SCHEMA == "earful.ledger/2"
    assert validate(events) == []
    report = check(events)
    assert report.valid and report.failures == ()
    assert report.outcome("M1") == report.outcome("M2") == report.outcome("L1") == PASS


def test_v1_ledger_is_refused_in_one_line_across_check_report_and_replay(tmp_path: Path, capsys):
    v1_events = [{**e, "schema": "earful.ledger/1"} for e in _v2_ledger()]
    v1_file = tmp_path / "legacy.ledger.jsonl"
    write_jsonl(v1_events, v1_file)
    for cmd in (["check", str(v1_file)], ["report", str(v1_file)]):
        status = main(cmd)
        err = capsys.readouterr().err.strip()
        assert status == REFUSED
        assert len(err.splitlines()) == 1
        assert "earful.ledger/1" in err and "0.3.3" in err

    src_bundle = Path(__file__).parent / "bundles" / "lk-1.5.6.book_then_interrupt.A2-rule"
    bundle_v1 = tmp_path / "legacy_bundle"
    shutil.copytree(src_bundle, bundle_v1)
    manifest_path = bundle_v1 / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["formats"]["ledger"] = "earful.ledger/1"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    write_jsonl(v1_events, bundle_v1 / "minimal.ledger.jsonl")
    status = main(["replay", str(bundle_v1)])
    err = capsys.readouterr().err.strip()
    assert status == REFUSED
    assert len(err.splitlines()) == 1
    assert "earful.ledger/1" in err and "0.3.3" in err


def test_unknown_witness_is_refused_in_one_line(tmp_path: Path, capsys):
    events = _v2_ledger()
    events[0]["data"]["witnesses"].append("future_witness")
    run = run_id(events[0]["data"])
    for e in events:
        e["run"] = run
    reason = refused(events)
    assert reason is not None and "'future_witness'" in reason
    assert validate(events) == [reason]
    path = tmp_path / "unknown.jsonl"
    write_jsonl(events, path)
    status = main(["check", str(path)])
    err = capsys.readouterr().err.strip()
    assert status == REFUSED and "'future_witness'" in err and len(err.splitlines()) == 1


def test_cjk_spaceless_interrupted_reply_passes_m1_and_m2():
    events = _v2_ledger(
        assistant_text="今晚我们有烤番茄汤和海鲈鱼",
        remembered_text="今晚我们有",
        interrupted=True,
    )
    assert validate(events) == []
    report = check(events)
    assert report.valid and report.failures == ()
    assert report.outcome("M1") == report.outcome("M2") == PASS
    assert held_words(["今晚我们有烤番茄汤和海鲈鱼"], "今晚我们有") == (0, 1)
    assert plain("今晚我们有烤番茄汤和海鲈鱼").startswith(plain("今晚我们有"))


def test_multipart_zero_indexed_reply_passes_m1_and_m2():
    events = _v2_ledger(assistant_text="One two three.", multi_part=True)
    assert validate(events) == []
    parts = [e["data"]["part"] for e in events if e["kind"] == "tts.synthesized"]
    assert parts == [0, 1]
    report = check(events)
    assert report.valid and report.failures == ()
    assert report.outcome("M1") == report.outcome("M2") == PASS


def test_unheard_speech_is_reported_as_note_without_contract_failure():
    events = _v2_ledger(delivered=[])
    assert validate(events) == []
    report = check(events)
    assert report.valid and report.failures == ()
    assert report.unheard == ("speech 0 ('Hi there.') reached no recognizer",)
    assert any(line.startswith("unheard  speech 0") for line in report.lines())


def test_unreached_tool_effect_disclosed_in_unapplied_validates_cleanly():
    note = "effect for 'pay' was declared and unused. The starting tools were []."
    events = _v2_ledger(
        effects=[{"tool": "pay", "intent": "pay-bill"}],
        intents=[{"intent": "pay-bill", "tools": ["pay"], "authorized": 1}],
        unapplied=[note],
    )
    assert validate(events) == []
    report = check(events)
    assert report.valid and report.unapplied == (note,)
    # Without disclosing it in run.end.unapplied, validation rejects it.
    undisclosed = copy.deepcopy(events)
    undisclosed[-1]["data"].pop("unapplied")
    assert any("not witnessed" in err for err in validate(undisclosed))


def test_holds_reads_explicit_parts_and_speeches():
    items = [
        {"type": "message", "role": "user", "text": "Hello", "speeches": [0]},
        {
            "type": "message",
            "role": "assistant",
            "text": "Hi there.",
            "parts": [{"call": 1, "utterance": None, "from": 0, "to": 9}],
        },
    ]
    h = holds(items)
    assert h.present == {0} and not h.stray and not h.unsaid
    assert h.remembered("reply 1") == "Hi there."
