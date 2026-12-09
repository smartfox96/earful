"""Tests for fault targeting, duplicate write faults (LC2), TD1, and AL/L1 defects."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from earful.core import bundle, ledger, metamorphic, search
from earful.core import case as cases
from earful.core.backend import BackendError, BackendTimeout, EffectBackend
from earful.core.checker import FAIL, PASS, check
from earful.core.fault_targets import fault_targets
from earful.core.predicate import Predicate
from earful.core.shrink import shrink
from earful.scripted.clock import now_us, run_virtual


def _seal(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run = ledger.run_id(events[0]["data"])
    return [{**e, "seq": i, "run": run} for i, e in enumerate(events)]


def _base_ledger(
    *,
    speeches: list[dict[str, Any]] | None = None,
    faults: list[dict[str, Any]] | None = None,
    contracts: dict[str, Any] | None = None,
    playout_start_us: int = 2_000_000,
    playout_end_us: int = 3_000_000,
    words_completed_us: list[int] | None = None,
    reply_text: str = "Hello world today.",
    reply_claims: list[dict[str, Any]] | None = None,
    extra_events: list[dict[str, Any]] | None = None,
    closed_us: int | None = None,
    with_playout: bool = True,
    end_us: int | None = None,
) -> list[dict[str, Any]]:
    sp = speeches or [
        {
            "speech": 0,
            "start_us": 500_000,
            "end_us": 1_000_000,
            "transcript": "Hi there.",
            "stt_delay_us": 100_000,
            "expects_reply": True,
            "backchannel": False,
            "retires": [],
        }
    ]
    completed = words_completed_us or [2_300_000, 2_600_000, 3_000_000]
    header: dict[str, Any] = {
        "case": "piece3",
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
        "contracts": contracts or {},
        "scenario": {
            "speeches": sp,
            "hangup_us": None,
            "intents": [
                {"intent": "book", "tools": ["book"], "authorized": 1},
                {"intent": "status", "tools": ["status"], "authorized": 1},
            ],
            "delays": [],
            "faults": faults or [],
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
                "backend": {"mode": "plain", "default_latency_us": 50_000},
            },
            "witnessed_tools": ["book"],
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
            "t_us": sp[0]["start_us"] + 50_000,
            "data": {"speech": 0},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.transcript_final",
            "t_us": sp[0]["end_us"] + sp[0]["stt_delay_us"],
            "data": {"speech": 0, "text": sp[0]["transcript"]},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.vad_end",
            "t_us": sp[0]["end_us"] + 200_000,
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
                        "text": sp[0]["transcript"],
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
                "text": reply_text,
                "tool_calls": [],
                "claims": reply_claims or [],
                "ttft_us": 50_000,
                "duration_us": 100_000,
            },
        },
    ]
    if with_playout and reply_text:
        words = reply_text.split()
        events.extend(
            [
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
                        "text": reply_text,
                        "stamps": list(range(1, len(words) + 1)),
                        "word_samples": [7200] * len(words),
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
                        "words_played": list(range(1, len(completed) + 1)),
                        "words_completed_us": completed,
                        "word_cut": None,
                        "word_cut_samples": 0,
                        "text_played": " ".join(words[: len(completed)]),
                        "pushed_us": playout_end_us - playout_start_us,
                        "position_us": playout_end_us - playout_start_us,
                        "interrupted": False,
                        "audible": True,
                    },
                },
            ]
        )
    if extra_events:
        events.extend(extra_events)
    final_items: list[dict[str, Any]] = [
        {
            "type": "message",
            "id": "m0",
            "role": "user",
            "text": sp[0]["transcript"],
            "interrupted": False,
            "speeches": [0],
        }
    ]
    if with_playout and reply_text:
        final_items.append(
            {
                "type": "message",
                "id": "m1",
                "role": "assistant",
                "text": reply_text,
                "interrupted": False,
                "parts": [{"call": 1, "utterance": None, "from": 0, "to": len(reply_text)}],
            }
        )
    end_t = end_us if end_us is not None else max(e["t_us"] for e in events) + 500_000
    run_end_data: dict[str, Any] = {
        "stamp_errors": 0,
        "executor_calls": 0,
        "underruns": 0,
        "harness_errors": [],
        "framework_warnings": 0,
    }
    if closed_us is not None:
        run_end_data["closed"] = {"t_us": closed_us, "reason": "session_closed"}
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
                "data": run_end_data,
            },
        ]
    )
    body = sorted(events[1:-2], key=lambda e: e["t_us"])
    return _seal([events[0], *body, events[-2], events[-1]])


# ---------------------------------------------------------------------------
# LC2: duplicate write honors backend faults and latency on its own request #
# ---------------------------------------------------------------------------


def test_lc2_duplicate_write_applies_declared_fault_and_latency():
    def run_dup(faults: dict[int, tuple[str, int | None]], latencies: dict[int, int]):
        async def main() -> list[dict[str, Any]]:
            lg = ledger.Ledger(now_us, run="run-0000000000000000")
            backend = EffectBackend(lg, faults=faults, latencies_us=latencies)
            backend.configure_lifecycle(duplicate_writes={1: None})
            for n in (1, 2):
                try:
                    await backend.write("book", {"n": n})
                except (BackendError, BackendTimeout):
                    pass
                await asyncio.sleep(1)
            await backend.settle_in_flight()
            return lg.events

        return run_virtual(main)

    # backend.error on request 2 (the duplicate) fails write 2 instead of committing it.
    ev_err = run_dup({2: ("backend.error", None)}, {})
    req2_outcomes = [
        e["kind"]
        for e in ev_err
        if e["kind"].startswith("effect.")
        and e["kind"] != "effect.requested"
        and e["data"]["request"] == 2
    ]
    assert req2_outcomes == ["effect.failed"]

    # backend.drop on request 2 drops write 2 (never commits).
    ev_drop = run_dup({2: ("backend.drop", 100_000)}, {})
    assert not any(e["kind"] == "effect.committed" and e["data"]["request"] == 2 for e in ev_drop)

    # backend.latency on request 2 applies 700_000 us to the duplicate write.
    ev_lat = run_dup({}, {2: 700_000})
    req2 = next(e for e in ev_lat if e["kind"] == "effect.requested" and e["data"]["request"] == 2)
    assert req2["data"]["latency_us"] == 700_000


# ---------------------------------------------------------------------------
# TD1 + fault targets + shrinker retargeting + bundle reporting
# ---------------------------------------------------------------------------


def test_td1_speech_insert_and_remove_shift_speech_faults():
    base: cases.Case = {
        "schema": cases.SCHEMA,
        "scenario": "mod:fn",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_000_000,
                "transcript": "First.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            {
                "start_us": 3_000_000,
                "end_us": 4_000_000,
                "transcript": "Second.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [
            {"of": "stt.revise", "nth": 2, "us": 200_000},
            {"of": "user.mid_speech_hangup", "nth": 2, "us": 100_000},
        ],
        "settings": {},
        "contracts": {},
    }
    # Inserting noise at 1.5 s (index 1) shifts faults on speech 2 -> speech 3.
    inserted = metamorphic._insert_noise(base, 1_500_000, 100_000)
    assert inserted is not None
    assert [(f["of"], f["nth"]) for f in inserted["faults"]] == [
        ("stt.revise", 3),
        ("user.mid_speech_hangup", 3),
    ]
    # Removing speech 0 shifts faults on speech 2 -> speech 1.
    dropped0 = cases.without_speech(base, 0)
    assert [(f["of"], f["nth"]) for f in dropped0["faults"]] == [
        ("stt.revise", 1),
        ("user.mid_speech_hangup", 1),
    ]
    # Removing speech 1 drops faults that targeted speech 1 (nth=2).
    dropped1 = cases.without_speech(base, 1)
    assert dropped1["faults"] == []


def test_fault_targets_shrinker_retargeting_and_bundle_diff(tmp_path: Path):
    two_speech_case: cases.Case = {
        "schema": cases.SCHEMA,
        "scenario": "mod:fn",
        "seed": 1,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_000_000,
                "transcript": "Check status.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            {
                "start_us": 3_000_000,
                "end_us": 3_500_000,
                "transcript": "Book a table.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
        ],
        "hangup_us": None,
        "delays": [],
        "faults": [{"of": "backend.timeout", "nth": 2, "us": 100_000}],
        "settings": {},
        "contracts": {},
    }

    def run_sim(c: cases.Case) -> list[dict[str, Any]]:
        # "Check status." writes intent "status"; "Book a table." writes intent "book".
        # A backend.timeout hitting the "book" write causes a duplicate "book" commit (breaks A2).
        extras: list[dict[str, Any]] = []
        book_req: int | None = None
        for idx, sp_doc in enumerate(c["speeches"], 1):
            intent = "book" if "Book" in sp_doc["transcript"] else "status"
            if intent == "book":
                book_req = idx
            t = 1_850_000 + idx * 10_000
            extras.append(
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.requested",
                    "t_us": t,
                    "data": {
                        "request": idx,
                        "intent": intent,
                        "tool": None,
                        "key": None,
                        "payload": {"n": idx},
                        "latency_us": 10_000,
                    },
                }
            )
            extras.append(
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.committed",
                    "t_us": t + 5_000,
                    "data": {
                        "request": idx,
                        "intent": intent,
                        "key": None,
                        "receipt": f"r{idx}",
                        "count_for_intent": 1,
                    },
                }
            )
        has_hit = book_req is not None and any(
            f["of"] == "backend.timeout" and f["nth"] == book_req for f in c["faults"]
        )
        if has_hit:
            n = len(c["speeches"])
            extras.append(
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.requested",
                    "t_us": 1_900_000,
                    "data": {
                        "request": n + 1,
                        "intent": "book",
                        "tool": None,
                        "key": None,
                        "payload": {"n": book_req},
                        "latency_us": 10_000,
                    },
                }
            )
            extras.append(
                {
                    "schema": ledger.SCHEMA,
                    "source": "backend",
                    "kind": "effect.committed",
                    "t_us": 1_905_000,
                    "data": {
                        "request": n + 1,
                        "intent": "book",
                        "key": None,
                        "receipt": "rdup",
                        "count_for_intent": 2,
                    },
                }
            )
        speeches = [{**s, "speech": i} for i, s in enumerate(c["speeches"])]
        return _base_ledger(
            speeches=speeches,
            faults=c["faults"],
            extra_events=extras,
        )

    found_ev = run_sim(two_speech_case)
    rep = check(found_ev)
    assert rep.valid
    assert rep.fault_targets == fault_targets(found_ev)
    assert any("backend.timeout 2: write 2 for 'book'" in t for t in rep.fault_targets)
    assert any(line.startswith("fault  backend.timeout 2:") for line in rep.lines())

    # Shrinker drops the extra speech AND retargets backend.timeout from #2 -> #1!
    pred = Predicate("A2", "rule")
    shrunk = shrink(two_speech_case, run_sim, pred, max_runs=50)
    assert len(shrunk.case["speeches"]) == 1
    assert shrunk.case["faults"] == [{"of": "backend.timeout", "nth": 1, "us": 100_000}]

    # Bundle records fault_targets for both found and minimal and notes they changed.
    bdir = tmp_path / "b"
    manifest = bundle.capture(bdir, two_speech_case, run_sim, pred, repeats=1, max_runs=50)
    assert manifest["original"]["fault_targets"] != manifest["minimal"]["fault_targets"]
    assert manifest["reduction"]["fault_targets_changed"] is True
    assert bundle.load(bdir).manifest["reduction"]["fault_targets_changed"] is True

    # Search does not blindly carry fault counts into a delay-redrawn profile variant.
    explored = search.explore(
        two_speech_case,
        run_sim,
        variables=(),
        faults=(),
        profiles=1,
    )
    profile_bases = [
        t.candidate for t in explored.tried if t.candidate.base.startswith("profile 1")
    ]
    assert any(c.base == "profile 1" and c.case["faults"] == [] for c in profile_bases)
    assert any(c.base.startswith("profile 1 + backend.timeout") for c in profile_bases)


# ---------------------------------------------------------------------------
# AL1, AL2, AL3, AL4, AL7, AL8, AL9, AL10, AL11
# ---------------------------------------------------------------------------


def test_al1_l2_tie_picks_longest_active_run_and_al8_dedupes_retires():
    # AL1: seg 1 ends at interruption point (2.6 s), seg 2 starts at 2.6 s and plays to 3.5 s.
    second = {
        "speech": 1,
        "start_us": 2_100_000,
        "end_us": 2_900_000,
        "transcript": "Stop now.",
        "stt_delay_us": 100_000,
        "expects_reply": False,
        "backchannel": False,
        "retires": ["book", "book"],  # AL8: duplicate intent must produce 1 A1 verdict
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
            "source": "world",
            "kind": "user.transcript_final",
            "t_us": 3_000_000,
            "data": {"speech": 1, "text": "Stop now."},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "world",
            "kind": "user.vad_end",
            "t_us": 3_100_000,
            "data": {"speech": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.started",
            "t_us": 2_600_000,
            "data": {"segment": 2, "utterance": 1},
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.finished",
            "t_us": 3_500_000,
            "data": {
                "segment": 2,
                "utterances": [1],
                "words_played": [],
                "words_completed_us": [],
                "word_cut": None,
                "word_cut_samples": 0,
                "text_played": "",
                "pushed_us": 900_000,
                "position_us": 900_000,
                "interrupted": False,
                "audible": True,
            },
        },
    ]
    ev = _base_ledger(
        speeches=[
            {
                "speech": 0,
                "start_us": 500_000,
                "end_us": 1_000_000,
                "transcript": "Hi there.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            second,
        ],
        playout_start_us=2_000_000,
        playout_end_us=2_600_000,  # seg 1 ends exactly at interruption point 2.6 s
        words_completed_us=[2_200_000, 2_400_000, 2_600_000],
        extra_events=extras,
    )
    rep = check(ev)
    assert rep.valid
    # AL1: L2 catches segment 2 playing past 2.6 s + 0.1 s bound!
    assert rep.outcome("L2") == FAIL
    # AL8: duplicate "book" in retires produces exactly one A1 verdict.
    assert len(rep.results["A1"].verdicts) == 1


def test_al4_a3_span_start_uses_later_segment_start():
    # Word 0 ("I") completes in seg 1 at 2.2 s; commit happens at 2.5 s; word 1 ("booked")
    # plays in seg 2 starting at 2.8 s -> A3 span_start must pass!
    extras = [
        {
            "schema": ledger.SCHEMA,
            "source": "backend",
            "kind": "effect.requested",
            "t_us": 2_000_000,
            "data": {
                "request": 1,
                "intent": "book",
                "tool": None,
                "key": None,
                "payload": {},
                "latency_us": 500_000,
            },
        },
        {
            "schema": ledger.SCHEMA,
            "source": "backend",
            "kind": "effect.committed",
            "t_us": 2_500_000,
            "data": {
                "request": 1,
                "intent": "book",
                "key": None,
                "receipt": "r1",
                "count_for_intent": 1,
            },
        },
        {
            "schema": ledger.SCHEMA,
            "source": "sink",
            "kind": "playout.started",
            "t_us": 2_800_000,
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
                "words_played": [2, 3],
                "words_completed_us": [3_100_000, 3_400_000],
                "word_cut": None,
                "word_cut_samples": 0,
                "text_played": "booked it.",
                "pushed_us": 600_000,
                "position_us": 600_000,
                "interrupted": False,
                "audible": True,
            },
        },
    ]
    ev = _base_ledger(
        contracts={"A3": {"claim_point": "span_start"}},
        reply_text="I booked it.",
        reply_claims=[{"intent": "book", "first_word": 1, "last_word": 2}],
        playout_start_us=2_000_000,
        playout_end_us=2_200_000,
        words_completed_us=[2_200_000],
        extra_events=extras,
    )
    rep = check(ev)
    assert rep.valid
    assert rep.outcome("A3") == PASS


def test_al2_al3_al7_al9_al10_al11_l1_fault_budget_and_excuses():
    # AL2: llm.stall of 2.0 s extends deadline from 3.0 s to 5.0 s -> audio at 4.8 s passes.
    ev_stall = _base_ledger(
        faults=[{"of": "llm.stall", "nth": 1, "us": 2_000_000}],
        playout_start_us=4_800_000,
        playout_end_us=5_400_000,
        words_completed_us=[5_000_000, 5_200_000, 5_400_000],
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "provider.fault_injected",
                "t_us": 1_850_000,
                "data": {"of": "llm.stall", "nth": 1, "us": 2_000_000},
            }
        ],
    )
    assert check(ev_stall).outcome("L1") == PASS

    # AL9: turn.late_eou of 2.0 s extends deadline from 3.0 s to 5.0 s -> audio at 4.8 s passes.
    ev_eou = _base_ledger(
        faults=[{"of": "turn.late_eou", "nth": 1, "us": 2_000_000}],
        playout_start_us=4_800_000,
        playout_end_us=5_400_000,
        words_completed_us=[5_000_000, 5_200_000, 5_400_000],
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "provider.fault_injected",
                "t_us": 1_200_000,
                "data": {"of": "turn.late_eou", "nth": 1, "us": 2_000_000},
            }
        ],
    )
    assert check(ev_eou).outcome("L1") == PASS

    # AL9: tts.reconnect_delay (2.0 s) extends deadline to 5.0 s -> audio at 4.8 s passes.
    ev_rec = _base_ledger(
        faults=[{"of": "tts.reconnect_delay", "nth": 1, "us": 2_000_000}],
        playout_start_us=4_800_000,
        playout_end_us=5_400_000,
        words_completed_us=[5_000_000, 5_200_000, 5_400_000],
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "provider.fault_injected",
                "t_us": 1_850_000,
                "data": {"of": "tts.reconnect_delay", "nth": 1, "us": 2_000_000},
            }
        ],
    )
    assert check(ev_rec).outcome("L1") == PASS

    # AL10: llm.cancelled_stream leaving reply empty owes no reply -> not_exercised, not FAIL.
    ev_cancel = _base_ledger(
        faults=[{"of": "llm.cancelled_stream", "nth": 1, "us": None}],
        reply_text="",
        with_playout=False,
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "provider.fault_injected",
                "t_us": 1_800_000,
                "data": {"of": "llm.cancelled_stream", "nth": 1, "us": None},
            }
        ],
    )
    assert check(ev_cancel).outcome("L1") == "not_exercised"

    # AL11: session.close_with_write_pending at 2.0 s (< 3.0 s deadline) excuses L1.
    ev_close_fault = _base_ledger(
        faults=[{"of": "session.close_with_write_pending", "nth": 1, "us": 50_000}],
        with_playout=False,
        extra_events=[
            {
                "schema": ledger.SCHEMA,
                "source": "world",
                "kind": "provider.fault_injected",
                "t_us": 2_000_000,
                "data": {"of": "session.close_with_write_pending", "nth": 1, "us": 50_000},
            }
        ],
    )
    assert check(ev_close_fault).outcome("L1") == "not_exercised"

    # AL7: framework closing before deadline excuses even when late audio plays afterwards.
    ev_closed = _base_ledger(
        playout_start_us=4_000_000,
        playout_end_us=4_600_000,
        words_completed_us=[4_200_000, 4_400_000, 4_600_000],
        closed_us=2_500_000,
    )
    assert check(ev_closed).outcome("L1") == "not_exercised"

    # AL3: an undelivered later speech must NOT supersede speech 0's obligation.
    ev_undeliv = _base_ledger(
        speeches=[
            {
                "speech": 0,
                "start_us": 500_000,
                "end_us": 1_000_000,
                "transcript": "Hi there.",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            {
                "speech": 1,
                "start_us": 2_000_000,
                "end_us": 2_500_000,
                "transcript": "Hello?",
                "stt_delay_us": 100_000,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
        ],
        with_playout=False,
        end_us=10_000_000,
    )
    assert check(ev_undeliv).outcome("L1") == FAIL
