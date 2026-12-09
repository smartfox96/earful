"""Regression tests for Piece 6 Batch 3 single slips (CL, HT, SA, K5, SC)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from earful import expect
from earful.cli import REFUSED, main
from earful.core import diff, html, schema
from earful.core.ledger import read_jsonl
from earful.scripted.cassette import RecordedModel, _claims
from earful.scripted.kernel.pending import is_application_code
from earful.scripted.model import Reply
from earful.scripted.playbook import Context, user_said
from earful.scripted.releases import admit
from earful.scripted.scaffold import placeholder
from earful.scripted.scaffold_target import FileTarget, entrypoint_kind


def _minimal_ledger() -> list[dict]:
    run = "run-0123456789abcdef"
    return [
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 0,
            "t_us": 0,
            "source": "harness",
            "kind": "run.start",
            "data": {
                "scenario": {"name": "demo", "speeches": []},
                "seed": 0,
                "framework": {"name": "livekit-agents", "version": "1.9.1"},
                "config": {},
            },
        },
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 1,
            "t_us": 1000,
            "source": "harness",
            "kind": "run.end",
            "data": {"duration_us": 1000},
        },
    ]


def test_cl2_empty_diff_aspects_refused_in_cli_and_api(tmp_path, capsys):
    ev = _minimal_ledger()
    with pytest.raises(ValueError, match="aspects must not be empty"):
        diff.compare_ledgers(ev, ev, aspects=())
    p1, p2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    for p in (p1, p2):
        p.write_text("\n".join(json.dumps(e) for e in ev) + "\n")
    assert main(["diff", str(p1), str(p2), "--aspects", ""]) == REFUSED
    assert "must not be empty" in capsys.readouterr().err


def test_cl3_entrypoint_kind_decides_on_parameters_not_comments():
    async def run_bot(transport, runner_args):
        # Mentions livekit in a comment only.
        return transport, runner_args

    assert entrypoint_kind(run_bot) == "pipecat-ai"

    async def lk_entry(ctx):
        return ctx

    assert entrypoint_kind(lk_entry) == "livekit-agents"


def test_cl8_and_cl10_file_target_symlink_and_errors(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    src = real_dir / "bot.py"
    src.write_text("def hello():\n    return 1\n")
    link_dir = tmp_path / "link"
    link_dir.symlink_to(real_dir)

    target = FileTarget.read(f"{src}:hello")
    assert target is not None
    lines = target.imports(link_dir)
    assert lines == ["from bot import hello"]

    # Outside sibling directory through symlink uses resolved directory for relpath.
    sub = tmp_path / "out_real" / "nested"
    sub.mkdir(parents=True)
    sub_link = tmp_path / "out_link"
    sub_link.symlink_to(sub)
    rel_lines = target.imports(sub_link, alias="_target")
    assert any("_target = _load_target()" in line for line in rel_lines)
    assert any("../../real/bot.py" in line for line in rel_lines)

    with pytest.raises(ValueError, match="no file"):
        FileTarget.read(f"{tmp_path / 'missing.py'}:hello")
    with pytest.raises(ValueError, match="bot.py has no 'nope'"):
        FileTarget.read(f"{src}:nope")


def test_cl10_init_malformed_reference_refused_before_framework(capsys):
    assert main(["init", "bot"]) == REFUSED
    err = capsys.readouterr().err
    assert "is named as module:Class" in err
    assert "livekit-agents" not in err


def test_cl11_scripted_turns_flag_removed():
    with pytest.raises(SystemExit) as exc_info:
        main(["init", "--scripted-turns", "mod:Agent"])
    assert exc_info.value.code == 2


def test_cl12_placeholder_handles_list_type_and_all_null_anyof():
    assert placeholder({"type": ["null", "integer"]}, {}) == 1
    assert placeholder({"type": ["null"]}, {}) is None
    assert placeholder({"anyOf": [{"type": "null"}]}, {}) is None


def test_cl13_admit_refuses_prerelease_of_lowest_supported():
    with pytest.raises(ImportError):
        admit("livekit-agents", "1.5.6rc1")
    with pytest.raises(ImportError):
        admit("livekit-agents", "1.5.6.dev0")
    with pytest.raises(ImportError):
        admit("pipecat-ai", "1.16.0a1")


def test_ht1_ht2_ht3_ht4_ht5_ht6_ht8_ht9_html_fixes():
    events = _minimal_ledger()
    run = events[0]["run"]
    # HT1: utterance split across two segments, all words played across the two segments.
    split_events = [
        events[0],
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 1,
            "t_us": 100_000,
            "source": "llm",
            "kind": "tts.synthesized",
            "data": {
                "utterance": 1,
                "call": 1,
                "part": 0,
                "handle": None,
                "text": "Hello world",
                "stamps": [1, 2],
                "word_samples": [4800, 4800],
                "sample_rate": 24000,
                "ttfb_us": 0,
                "started_us": 100_000,
            },
        },
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 2,
            "t_us": 100_000,
            "source": "sink",
            "kind": "playout.started",
            "data": {"segment": 1, "utterance": 1},
        },
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 3,
            "t_us": 300_000,
            "source": "sink",
            "kind": "playout.finished",
            "data": {
                "segment": 1,
                "interrupted": False,
                "audible": True,
                "utterances": [1],
                "position_us": 200_000,
                "pushed_us": 200_000,
                "words_played": [1],
                "words_completed_us": [300_000],
                "word_cut": None,
                "word_cut_samples": 0,
                "text_played": "Hello",
            },
        },
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 4,
            "t_us": 350_000,
            "source": "sink",
            "kind": "playout.started",
            "data": {"segment": 2, "utterance": 1},
        },
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 5,
            "t_us": 550_000,
            "source": "sink",
            "kind": "playout.finished",
            "data": {
                "segment": 2,
                "interrupted": False,
                "audible": True,
                "utterances": [1],
                "position_us": 200_000,
                "pushed_us": 200_000,
                "words_played": [2],
                "words_completed_us": [550_000],
                "word_cut": None,
                "word_cut_samples": 0,
                "text_played": "world",
            },
        },
        {**events[1], "seq": 6, "t_us": 600_000, "data": {"duration_us": 600_000}},
    ]
    page = html.render(split_events)
    assert "not played" not in page
    # HT3: JS picks leftmost hit via querySelectorAll.
    assert "querySelectorAll('.hit.'+CSS.escape(k))" in page
    # HT9: separate legend entries for cancelled and no outcome.
    assert "tool call that was cancelled" in page
    assert "tool call with no outcome" in page

    # HT2: ValueError in caller expect propagates instead of being masked as PolicyError.
    golden = read_jsonl(
        Path(__file__).resolve().parent / "golden" / "lk-1.9.1.greeting.ledger.normalized.jsonl"
    )
    bad_exp = expect(
        "count",
        expect.always(~expect.event("user.transcript_final", text=lambda text: int(text) > 0)),
    )
    with pytest.raises(ValueError, match="invalid literal"):
        html.render(golden, expect=[bad_exp])

    # HT5: huge t_us fails schema validation and renders without OverflowError.
    huge_events = [events[0], {**events[1], "t_us": 10**30}]
    assert schema.validate(huge_events)
    assert html.render(huge_events)

    # HT6: non-dict data shown in event table and selection bar.
    non_dict = [events[0], {**events[1], "data": ["raw", 42]}]
    page_non_dict = html.render(non_dict)
    assert "[&quot;raw&quot;, 42]" in page_non_dict or '["raw", 42]' in page_non_dict

    # HT8: second user.hangup gets a mark in the timeline.
    two_hangups = [
        events[0],
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 1,
            "t_us": 100,
            "source": "world",
            "kind": "user.hangup",
            "data": {},
        },
        {
            "schema": "earful.ledger/2",
            "run": run,
            "seq": 2,
            "t_us": 200,
            "source": "world",
            "kind": "user.hangup",
            "data": {},
        },
        {**events[1], "seq": 3, "t_us": 300},
    ]
    page_hangups = html.render(two_hangups)
    assert 'data-i="2"' in page_hangups


def test_sa1_sa6_sa7_cassette_and_playbook_fixes(tmp_path):
    # SA1: claim phrase punctuation stripped + bare string accepted.
    reply = Reply(text="Great, your table is booked!")
    tagged = _claims([], reply, {"book": "booked!"})
    assert len(tagged.claims) == 1
    assert tagged.claims[0].intent == "book"
    assert tagged.claims[0].first_word == 4

    # SA6: callable & Condition and callable | Condition work.
    ctx = Context.of([{"type": "message", "role": "user", "text": "hello world"}])
    and_cond = (lambda c: True) & user_said("hello")
    or_cond = (lambda c: False) | user_said("hello")
    assert and_cond(ctx) is True
    assert or_cond(ctx) is True

    # SA7: broken cassette defers load error until first call, wording KeyError clearly.
    broken = tmp_path / "broken.cassette.json"
    broken.write_text(
        json.dumps(
            {
                "schema": "earful.cassette/1",
                "schema_minor": 0,
                "model": "test",
                "entries": [{"context": []}],
            }
        )
    )
    model = RecordedModel(broken)
    with pytest.raises(ValueError, match="missing field 'reply'"):
        model([])


def test_k5_is_application_code_handles_sibling_dirs_and_voice_packages(tmp_path):
    vp = tmp_path / "voice-packages" / "app.py"
    vp.parent.mkdir(parents=True)
    vp.write_text("x = 1\n")
    assert is_application_code(SimpleNamespace(co_filename=str(vp))) is True

    sp = tmp_path / "site-packages" / "lib.py"
    sp.parent.mkdir(parents=True)
    sp.write_text("x = 1\n")
    assert is_application_code(SimpleNamespace(co_filename=str(sp))) is False

    earful_sibling = Path(__file__).resolve().parents[1] / "src" / "earful_demo" / "app.py"
    assert is_application_code(SimpleNamespace(co_filename=str(earful_sibling))) is True
