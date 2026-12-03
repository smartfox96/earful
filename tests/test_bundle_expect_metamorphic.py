"""Declarative expectations and paired ledgers kept in a failure bundle."""

import json

import pytest
from test_provider_faults_and_metamorphic import _base_case, _build_ledger

from earful import expect
from earful.core import bundle, html
from earful.core.ledger import ledger_hash, write_jsonl
from earful.core.predicate import ExpectationPredicate, Predicate
from earful.core.temporal import Expectation, Formula, Trace


def test_formula_round_trip_preserves_witnesses_and_descriptions():
    events = _build_ledger(_base_case(), paused=True)
    end = expect.event("run.end")
    absent = expect.agent_state("waiting")
    selectors = [
        end,
        expect.event("tool.called", arguments={"size": 2}),
        expect.event("llm.request", items=({"role": "user", "data": [None, True, 0.5]},)),
        expect.user_speech(0, transcript="table"),
        expect.model_call(1, agent="Host", phase="request"),
        expect.model_call(text="hello"),
        expect.tool_call("book_table", phase="called"),
        expect.effect_committed("book"),
        expect.word_played(claim="book", text="table"),
        expect.sink_audible(),
        absent,
    ]
    formulas = [
        *selectors,
        expect.always(~absent),
        expect.never(end),
        expect.henceforth(end | absent),
        expect.eventually(end & absent),
        expect.always(end >> expect.within(0.75, absent)),
        expect.before(end, selectors[3]),
        expect.previously(end),
        expect.holds_until(~absent, absent, must_release=True),
    ]
    for formula in formulas:
        frozen = json.loads(json.dumps(formula.to_json(), sort_keys=True))
        restored = expect.Formula.from_json(frozen)
        assert restored.describe() == formula.describe()
        for item in (restored, formula):
            assert item.to_json() == frozen
        left, right = Trace(events), Trace(events)
        assert [restored.eval_at(left, i) for i in range(len(left))] == [
            formula.eval_at(right, i) for i in range(len(right))
        ]
        exp = expect("order", formula)
        assert Expectation.from_json(json.loads(json.dumps(exp.to_json()))).evaluate(
            events
        ) == exp.evaluate(events)
    for spec, selector in [
        ({"op": "tool_call", "name": "book_table"}, expect.tool_call("book_table")),
        ({"op": "effect_committed", "intent": "book"}, expect.effect_committed("book")),
    ]:
        assert Formula.from_json(spec).describe() == selector.describe()


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"op": "sleep"},
        {"op": "not"},
        {"op": "within", "target": {}, "bound_s": 1},
        {"op": "word_played", "text": []},
        {"op": "event", "kind": 1},
        {"op": "sink_audible", "extra": True},
    ],
)
def test_malformed_formula_is_refused(data):
    with pytest.raises(ValueError):
        Formula.from_json(data)


def test_callable_matchers_cannot_be_frozen(tmp_path):
    for leaf in [
        expect.user_speech(transcript=lambda _: True),
        expect.model_call(text=str),
        expect.word_played(text=bool),
        expect.event("run.end", nested=[{"x": object()}]),
    ]:
        exp = expect("missing", expect.never(leaf))
        with pytest.raises(ValueError, match="Python callable matcher"):
            exp.to_json()
        with pytest.raises(ValueError, match="Python callable matcher"):
            bundle.capture(tmp_path, _base_case(), _build_ledger, ExpectationPredicate(exp))


def _replace_minimal(directory, manifest, events):
    write_jsonl(events, directory / "minimal.ledger.jsonl", normalized=True)
    manifest["minimal"]["hash"] = ledger_hash(events)
    (directory / bundle.MANIFEST).write_text(json.dumps(manifest))


def test_frozen_expectation_is_judged_offline_and_at_replay(tmp_path):
    exp = expect("uninterrupted", expect.never(expect.event("playout.paused")))
    case = _base_case()

    def buggy(c):
        return _build_ledger(c, paused=True)

    manifest = bundle.capture(
        tmp_path, case, buggy, Predicate("expect", exp.name), expect=[exp], max_runs=8
    )
    kept = bundle.load(tmp_path)
    assert manifest["schema_minor"] == 3
    missing = {**manifest, "predicate": {"contract": "expect", "rule": exp.name}}
    assert bundle.validate(missing)
    assert bundle.validate(
        {**manifest, "predicate": {**manifest["predicate"], "rule": "different"}}
    )
    assert manifest["predicate"]["expectation"] == exp.to_json()
    assert manifest["minimal"]["findings"] == [f.detail for f in exp.findings(kept.ledger())]
    red = bundle.replay(kept, buggy)
    assert red.reproduced and red.identical and red.judged
    assert bundle.replay(kept, _build_ledger).clean
    page = html.render_bundle(tmp_path)
    assert 'id="c-expect"' in page and "uninterrupted" in page and "Formula: <code>never(" in page
    _replace_minimal(tmp_path, manifest, _build_ledger(kept.minimal))
    with pytest.raises(ValueError, match="minimal.ledger.jsonl"):
        bundle.load(tmp_path)


@pytest.mark.parametrize("relation", ["noise-invariance", "retry-idempotency"])
def test_relation_bundle_compares_both_ledgers_offline_and_at_replay(tmp_path, relation):
    case = _base_case(mode="keyed")
    if relation == "noise-invariance":
        noise = {
            **case["speeches"][0],
            "transcript": "",
            "start_us": 3_000_000,
            "end_us": 3_150_000,
            "expects_reply": False,
        }
        variant = {**case, "speeches": [*case["speeches"], noise]}
    else:
        variant = {**case, "faults": [{"of": "backend.timeout", "nth": 1, "us": 100_000}]}

    def buggy(c):
        return _build_ledger(
            c,
            mode="keyed",
            paused=any(not s["transcript"] for s in c["speeches"]),
            commits=2 if c["faults"] else 1,
        )

    pred = Predicate("METAMORPHIC", relation)
    with pytest.raises(ValueError, match="baseline"):
        bundle.capture(tmp_path, variant, buggy, pred)
    manifest = bundle.capture(tmp_path, variant, buggy, pred, author=case, max_runs=10)
    assert manifest["schema_minor"] == 3 and manifest["predicate"]["relation"] == relation
    missing = {**manifest, "predicate": {"contract": pred.contract, "rule": relation}}
    assert bundle.validate(missing)
    assert bundle.validate(
        {**manifest, "predicate": {**manifest["predicate"], "rule": "different"}}
    )
    kept = bundle.load(tmp_path)
    assert kept.original == case and kept.ledger("original") == buggy(case)
    assert not manifest["original"]["findings"] and manifest["minimal"]["findings"]
    red = bundle.replay(kept, buggy)
    assert red.reproduced and red.identical and red.outcomes == ("fail",) * 3
    assert bundle.replay(kept, _build_ledger).clean
    page = html.render_bundle(tmp_path, "original")
    assert "baseline (as found)" in page and "variant (reduced)" in page

    def refuses_baseline(c):
        if c == case:
            raise ValueError("baseline unavailable")
        return buggy(c)

    refused = bundle.replay(kept, refuses_baseline)
    assert refused.outcomes == (None,) * 3 and not refused.judged and not refused.repeatable
    assert "baseline unavailable" in refused.invalid[0]
    counter = 0

    def changing_baseline(c):
        nonlocal counter
        events = buggy(c)
        if c == case:
            counter += 1
            events[-1]["data"]["framework_warnings"] = counter
        return events

    changed = bundle.replay(kept, changing_baseline)
    assert changed.reproduced and not changed.repeatable and not changed.identical
    _replace_minimal(tmp_path, manifest, kept.ledger("original"))
    with pytest.raises(ValueError, match="minimal.ledger.jsonl"):
        bundle.load(tmp_path)
