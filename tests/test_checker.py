"""The checker on recorded and hand-edited ledgers."""

import copy
import dataclasses
import json
import re
from pathlib import Path

import pytest

from earful.core.checker import (
    FAIL,
    NOT_EXERCISED,
    PASS,
    UNOBSERVABLE,
    ContractFailure,
    PolicyError,
    check,
)
from earful.core.checker.policy import POLICIES, parse, parse_all
from earful.core.checker.report import (
    CODES,
    LOST,
    MISSING,
    NOTHING,
    RULES,
    Finding,
    allowed,
    required,
    result,
    rule_names,
    verdict,
)
from earful.core.checker.view import (
    View,
    unseeded,
)
from earful.core.ledger import read_jsonl, run_id

GOLDEN = Path(__file__).parent / "golden"
CHECKER = Path(__file__).parent.parent / "src" / "earful" / "core" / "checker"
INTENT = "book-table-1"


def load(release, case):
    return read_jsonl(GOLDEN / f"lk-{release}.{case}.ledger.normalized.jsonl")


def seal(events):
    """Renumber and re-identify an edited ledger, so only the edit is under test."""
    run = run_id(events[0]["data"])
    for seq, event in enumerate(events):
        event["seq"], event["run"] = seq, run
    return events


def of(events, kind, n=0):
    return [e for e in events if e["kind"] == kind][n]


def context(events, call):
    return next(e for e in events if e["kind"] == "llm.request" and e["data"]["call"] == call)[
        "data"
    ]["items"]


def declare(events, **contracts):
    events[0]["data"]["contracts"] = contracts
    return seal(events)


def rules(report, contract):
    return sorted({f.rule for v in report.results[contract].failures for f in v.findings})


@pytest.fixture
def fixed():
    """book_then_interrupt on a release with #3702 repaired: every contract holds."""
    return load("1.8.12", "book_then_interrupt")


@pytest.fixture
def affected():
    return load("1.5.6", "book_then_interrupt")


@pytest.fixture
def barge():
    return load("1.8.12", "barge_in_mid_word")


def _release(path):
    return tuple(int(n) for n in path.name[3:].split(".")[:3])  # after lk- or pc-


@pytest.mark.parametrize(
    "path", sorted(GOLDEN.glob("*.jsonl")), ids=lambda p: p.name.rsplit(".", 3)[0]
)
def test_reference_ledgers_get_the_documented_outcomes(path):
    release, case = _release(path), path.name.split(".")[3]
    expected = {
        "A1": NOT_EXERCISED,
        "A2": NOT_EXERCISED,
        "A3": NOT_EXERCISED,
        "M1": PASS,
        "M2": PASS,
        "L1": PASS,
        "L2": PASS,
    }
    if case == "book_then_interrupt":
        has_3702 = path.name.startswith("lk-") and release < (1, 6, 6)
        expected.update(A2=FAIL if has_3702 else PASS, A3=PASS, M2=FAIL if has_3702 else PASS)
    if case == "speak_over_new_turn" and release < (1, 5, 7):
        expected["L2"] = FAIL
    if case == "reserve_table":
        expected.update(A2=PASS, A3=PASS)
    if case in ("greeting", "reserve_table", "own_pipeline", "hangs_up"):
        expected["L2"] = NOT_EXERCISED  # the user never speaks while a reply is in flight
    if case == "hangs_up":  # the user leaves before the confirmation's last word is heard
        expected.update(A2=PASS)
    if case == "cough_during_tool_call":
        expected.update(A2=PASS, M1=NOT_EXERCISED, L1=FAIL, L2=NOT_EXERCISED)
    if case == "entrypoint_greeting":
        expected.update(L2=NOT_EXERCISED)
    if case == "http_keyed_retry":
        expected.update(A2=PASS, L2=NOT_EXERCISED)
    if case == "realtime_book_then_interrupt":
        expected.update(A2=PASS, A3=PASS)
    if case == "async_tool_interrupted":
        expected.update(A2=PASS, A3=PASS, L2=NOT_EXERCISED)
    if case == "cut_without_word_times":
        expected.update(A2=PASS, M1=FAIL, L2=NOT_EXERCISED)
    if case == "retires_intent":
        expected.update(A1=PASS, A2=PASS)
    assert check(read_jsonl(path)).outcomes() == expected


@pytest.mark.parametrize(
    "path", sorted(GOLDEN.glob("*.jsonl")), ids=lambda p: p.name.rsplit(".", 3)[0]
)
def test_the_checker_never_changes_the_ledger_it_is_given(path):
    events = read_jsonl(path)
    before = copy.deepcopy(events)
    check(events)
    assert events == before


def test_an_invalid_run_yields_no_verdicts(fixed):
    fixed[-1]["data"]["stamp_errors"] = 1
    report = check(fixed)
    assert not report.valid and report.results == {}
    assert "reached the sink altered" in report.invalid[0]


def test_each_declared_contract_is_checked_by_the_module_named_after_it():
    from importlib import import_module

    from earful.core.checker.contracts import DECLARED

    for name in DECLARED:
        module = import_module(f"earful.core.checker.{name.lower()}")
        assert callable(module.check) and name in (module.__doc__ or ""), name


CHECKER = Path(__file__).resolve().parents[1] / "src" / "earful" / "core" / "checker"


def test_the_rules_that_can_break_are_those_the_checker_names(fixed):
    assert list(RULES) == list(POLICIES) == list(check(fixed).results)
    for contract, rules in RULES.items():
        module = contract.lower()
        paths = [CHECKER / f"{module}.py", *CHECKER.glob(f"{module}_*.py")]
        source = "\n".join(path.read_text() for path in paths)
        named = set(re.findall(r'Finding\(\s*"([^"]+)"', source))
        named |= set(re.findall(r'"(milestone \d)"', source))
        assert named == set(rules), contract
    assert "M2/rule d" in rule_names() and len(rule_names()) == sum(map(len, RULES.values()))
    with pytest.raises(ValueError, match="A2 has no rule 'rule z'; its rules are"):
        verdict("A2", {}, "", findings=[Finding("rule z", "")])


def test_a_rule_that_is_allowed_or_a_contract_that_is_required_has_to_exist(fixed):
    report = check(fixed)
    assert allowed(["A2/rule", "M2/rule d"]) == allowed("A2/rule") | {"M2/rule d"}
    assert required("A2") == ["A2"] and required(["L1", "A3"]) == ["L1", "A3"]
    assert allowed(["A2/outside-backend"]) == {"A2/outside-backend"}  # evidence lost
    names = "one of: A1/rule, .*L2/rule b; or evidence lost, .* one of: A1/outside-backend, .*"
    for nothing in (["A3"], ["Z9/rule"], ["A2/rule b"], ["nonsense"], ["/rule"], ["L2/no-origin"]):
        # Refused although nothing broke: the name is checked before the run is judged.
        with pytest.raises(ValueError, match=f"no contract rule .* {names}L1/tool-unwitnessed$"):
            report.assert_contracts(allow=nothing)
    for nothing in (["A9"], ["A2/rule"], [""]):
        with pytest.raises(ValueError, match="no contract .* are: A1, A2, A3, M1, M2, L1, L2$"):
            report.assert_contracts(require=nothing)


def test_a_required_contract_that_was_not_exercised_fails_the_assertion_and_says_why(fixed):
    report = check(fixed)
    assert report.outcome("A1") == NOT_EXERCISED and report.outcome("A2") == PASS
    report.assert_contracts(require=["A2", "A3"])
    why = "was not exercised: the run has no speech that retires an intent and whose"
    assert list(report.unjudged(["A2", "A1"])) == ["A1"] and why in report.unjudged("A1")["A1"]
    with pytest.raises(ContractFailure) as caught:
        report.assert_contracts(require=["A2", "A1"], what="the booking")
    said = str(caught.value).split("\n\n")
    assert said[0] == "the booking has no pass or fail for the required A1"
    assert said[1].startswith(f"A1 {why}") and said[2].startswith(
        f"{report.session_scope}\nA1  not_exercised  Retired intent\nA2  pass"
    )


def test_a_required_contract_that_is_unobservable_fails_the_assertion_and_says_why(affected):
    hidden = check(_without_backend(retire(affected)))
    assert hidden.outcome("A2") == hidden.outcome("A3") == UNOBSERVABLE
    assert hidden.broken() == ["M2/rule d"]
    lost = ["A1/outside-backend", "A2/outside-backend", "A3/outside-backend"]
    assert hidden.lost() == lost
    hidden.assert_contracts(allow=["M2/rule d", *lost])
    with pytest.raises(ContractFailure) as caught:
        hidden.assert_contracts(allow=["M2/rule d"])
    names = ", ".join(f"{name} (Tool wrote outside backend)" for name in lost)
    assert str(caught.value).startswith(f"the run lost the evidence for {names}\n\n")
    with pytest.raises(ContractFailure) as caught:
        hidden.assert_contracts(allow=lost, require=["A2", "M2"])
    head, why, _ = str(caught.value).split("\n\n", 2)
    assert head == (
        "the run breaks M2/rule d (Missing or altered tool result in context)"
        " and has no pass or fail for the required A2"
    )
    assert why == (
        "A2 lost its evidence: a tool for the intent was called but nothing reached the "
        "backend (outside-backend)"
    )


def test_a_required_contract_that_fails_by_an_allowed_rule_was_judged(affected):
    report = check(affected)
    assert report.outcome("A2") == FAIL
    report.assert_contracts(allow=["A2/rule", "M2/rule d"], require=["A2", "M2"])
    cut = check(affected[:-1])
    assert cut.unjudged(["A2"]) == {}
    with pytest.raises(ContractFailure, match="not valid evidence"):
        cut.assert_contracts(require=["A2"])


def test_a_verdict_that_fails_keeps_the_codes_of_the_evidence_it_lost(fixed):
    for e in fixed:
        if e["kind"] == "tool.returned":  # an object as the tool's value: no stable text
            e["data"]["output"], e["data"]["text"] = {"unrepresentable": "Receipt"}, None
    assert check(seal(copy.deepcopy(fixed))).lost() == ["M2/no-stable-text"]
    for e in fixed:
        if e["kind"] in ("llm.request", "history.final"):  # the call shown with other arguments
            for item in e["data"]["items"]:
                if item["type"] == "function_call":
                    item["arguments"] = '{"party_size": 2}'
    report = check(seal(fixed))
    assert report.broken() == ["M2/rule f"]
    assert report.lost() == ["M2/no-stable-text"]
    from test_crosscheck import as_real

    from earful.core.crosscheck import compare

    compared = compare(fixed, as_real(fixed))
    assert list(compared.rules) == list(compared.real_rules) == report.broken()
    with pytest.raises(ContractFailure, match="lost the evidence for M2/no-stable-text"):
        report.assert_contracts(allow=["M2/rule f"])


def test_a_verdict_cites_the_events_and_witnesses_it_rests_on(affected):
    report = check(affected)
    (failed,) = report.results["A2"].failures
    kinds = {affected[seq]["kind"] for seq in failed.evidence}
    assert kinds == {"effect.requested", "effect.committed"}
    assert failed.witnesses == ("backend",)
    assert all("framework" not in v.witnesses for r in report.results.values() for v in r.verdicts)
    json.dumps(report.to_json())  # the whole report is plain JSON
    assert report.to_json()["contracts"] == "earful.contracts/3"


@pytest.mark.parametrize(
    "contracts, message",
    [
        ({"M1": {"ahead_uss": 0}}, "unknown policy values"),
        ({"M1": {"ahead_us": "a while"}}, "wrong kind of value"),
        ({"L2": {"stop_bound_us": -1}}, "wrong kind of value"),
        ({"A3": {"claim_point": "middle"}}, "must be one of"),
        ({"A1": {"in_flight": 1}}, "wrong kind of value"),
        ({"A1": {"reissue_allowed": [INTENT, 1]}}, "wrong kind of value"),
        ({"L1": {"slack_us": True}}, "wrong kind of value"),
        ({"M1": {"check_interrupted_flag": 1}}, "wrong kind of value"),
    ],
)
def test_a_policy_value_the_contract_does_not_define_is_refused(fixed, contracts, message):
    with pytest.raises(PolicyError, match=message):
        check(declare(fixed, **contracts))


def test_a_policy_for_a_contract_that_does_not_exist_is_refused(fixed):
    with pytest.raises(PolicyError, match=r"unknown contracts \['Z1'\]; choose from"):
        parse_all({"Z1": {}, "A1": {}})
    report = check(declare(fixed, Z1={}))
    assert not report.valid and "Z1" in report.invalid[0]


def test_a_policy_time_may_be_zero_and_may_not_be_less():
    times = [
        (contract, f.name)
        for contract, cls in POLICIES.items()
        for f in dataclasses.fields(cls)
        if isinstance(f.default, int) and not isinstance(f.default, bool)
    ]
    assert len(times) == 7
    for contract, name in times:
        assert getattr(parse(contract, {name: 0}), name) == 0
        with pytest.raises(PolicyError, match="wrong kind of value: -1"):
            parse(contract, {name: -1})


def retire(events, speech=1):
    events[0]["data"]["scenario"]["speeches"][speech]["retires"] = [INTENT]
    return seal(events)


def test_a1_a_write_requested_before_the_retirement_is_not_a_violation(fixed):
    assert check(retire(fixed)).outcome("A1") == PASS


def test_a1_a_write_requested_after_the_retirement_fails_unless_reissue_is_allowed(affected):
    report = check(retire(affected))
    assert report.outcome("A1") == FAIL
    assert report.results["A1"].failures[0].measures["writes_after_retirement"] == 1
    allowed = declare(retire(copy.deepcopy(affected)), A1={"reissue_allowed": [INTENT]})
    assert check(allowed).outcome("A1") == PASS


def _commit_after_retirement(events):
    """Move the commit to just after the second speech's transcript: an in-flight write."""
    events = retire(events)
    commit = of(events, "effect.committed")
    events.remove(commit)
    final = of(events, "user.transcript_final", 1)
    commit["t_us"] = final["t_us"]
    events.insert(events.index(final) + 1, commit)
    return seal(events)


def test_a1_an_in_flight_write_may_finish_by_default(fixed):
    report = check(_commit_after_retirement(fixed))
    (v,) = report.results["A1"].verdicts
    assert v.outcome == PASS and v.flags == ("late_commit",)


def test_a1_an_in_flight_write_fails_when_the_policy_forbids_it(fixed):
    events = declare(_commit_after_retirement(fixed), A1={"in_flight": "must_not_commit"})
    report = check(events)
    assert report.outcome("A1") == FAIL and rules(report, "A1") == ["in-flight"]


def _retired_beside(events, anchor, *, after):
    """The correcting transcript arrives at the instant of ``anchor``, just before or after it."""
    point = of(retire(events), "user.transcript_final", 1)
    events.remove(point)
    point["t_us"] = anchor["t_us"]
    events.insert(events.index(anchor) + after, point)
    return seal(events)


@pytest.mark.parametrize(
    "kind, after, outcome, writes, late",
    [
        ("effect.requested", False, FAIL, 1, 0),
        ("effect.requested", True, PASS, 0, 1),
        ("effect.committed", False, PASS, 0, 1),
        ("effect.committed", True, PASS, 0, 0),
    ],
)
def test_a1_a_write_at_the_instant_of_the_retirement_is_judged_by_which_came_first(
    affected, kind, after, outcome, writes, late
):
    """The second booking is requested and committed at one instant, as the correction arrives."""
    events = _retired_beside(affected, of(affected, kind, 1), after=after)
    (v,) = check(copy.deepcopy(events)).results["A1"].verdicts
    assert v.outcome == outcome
    assert (v.measures["writes_after_retirement"], v.measures["late_commits"]) == (writes, late)
    assert v.flags == (("late_commit",) if late else ())
    strict = check(declare(events, A1={"in_flight": "must_not_commit"}))
    assert rules(strict, "A1") == (["rule"] if writes else ["in-flight"] if late else [])


def _without_backend(events):
    return seal([e for e in events if not e["kind"].startswith("effect.")])


def test_an_intent_is_unobservable_when_its_tool_does_not_write_through_the_backend(affected):
    report = check(_without_backend(retire(affected)))
    assert report.outcome("A1") == UNOBSERVABLE
    assert report.outcome("A2") == UNOBSERVABLE
    assert report.outcome("A3") == UNOBSERVABLE
    reasons = {v.findings[0].detail for name in ("A2", "A3") for v in report.results[name].verdicts}
    assert reasons == {"a tool for the intent was called but nothing reached the backend"}


@pytest.mark.parametrize("after, outcome", [(False, UNOBSERVABLE), (True, PASS)])
def test_a1_a_tool_that_leaves_nothing_in_the_backend_matters_if_called_after_the_retirement(
    fixed, after, outcome
):
    """The correction arrives at the instant the tool is called, just before or just after."""
    events = _without_backend(fixed)
    events = _retired_beside(events, of(events, "tool.called"), after=after)
    assert check(events).outcome("A1") == outcome


def _moved(events, event, t_us):
    event["t_us"] = t_us
    return seal(sorted(events, key=lambda e: e["t_us"]))


@pytest.mark.parametrize("off_us, outcome", [(-1, UNOBSERVABLE), (0, UNOBSERVABLE), (1, FAIL)])
def test_a3_a_tool_first_called_after_the_claim_was_heard_cannot_have_made_it_true(
    fixed, off_us, outcome
):
    """The claim is heard at 7.92 s. A write the backend cannot see needs a call by then."""
    events = _without_backend(fixed)
    heard = of(events, "playout.finished", 1)["data"]["words_completed_us"][-1]
    events = _moved(events, of(events, "tool.returned"), heard + off_us)
    events = _moved(events, of(events, "tool.called"), heard + off_us)
    (claim,) = check(events).results["A3"].verdicts
    assert claim.outcome == outcome
    if outcome == FAIL:
        assert "never committed" in claim.findings[0].detail


def test_once_the_backend_has_a_write_for_an_intent_a_call_that_wrote_nothing_wrote_nothing(
    affected,
):
    """The second booking leaves no request: the backend's record of the intent is complete."""
    events = retire(affected)
    second = of(events, "effect.requested", 1)["data"]["request"]
    kept = [
        e
        for e in events
        if not (e["kind"].startswith("effect.") and e["data"]["request"] == second)
    ]
    assert (
        len(kept) == len(events) - 2 and len([e for e in kept if e["kind"] == "tool.called"]) == 2
    )
    report = check(seal(kept))
    assert (report.outcome("A1"), report.outcome("A2"), report.outcome("A3")) == (PASS, PASS, PASS)


def test_a3_any_commit_for_the_intent_makes_a_later_claim_true(affected):
    """The second authorized booking fails just before the claim is heard; the first stands."""
    affected[0]["data"]["scenario"]["intents"][0]["authorized"] = 2
    second = of(affected, "effect.committed", 1)
    second["kind"] = "effect.failed"
    del second["data"]["receipt"], second["data"]["count_for_intent"]
    report = check(seal(affected))
    assert report.outcome("A3") == PASS
    assert report.results["A2"].verdicts[0].measures["failed"] == 1


RECEIPT = "send-receipt"


def _written_for_a_receipt(events):
    """A second intent shares the booking tool, and the first write is the receipt's."""
    events[0]["data"]["scenario"]["intents"].append(
        {"intent": RECEIPT, "tools": ["create_reservation"], "authorized": 1}
    )
    for kind in ("effect.requested", "effect.committed"):
        of(events, kind)["data"]["intent"] = RECEIPT
    return seal(events)


def test_a3_a_commit_for_another_intent_does_not_make_a_claim_true(fixed):
    report = check(_written_for_a_receipt(fixed))
    (claim,) = report.results["A3"].verdicts
    assert claim.instance["intent"] == INTENT and claim.outcome == FAIL
    assert "was never committed" in claim.findings[0].detail
    assert [v.outcome for v in report.results["A2"].verdicts] == [PASS]  # the receipt's


def test_a_call_that_wrote_nothing_is_unobservable_although_another_intent_wrote(affected):
    """The second booking left no request, and the only write is the receipt's: whether that
    call booked is outside what the backend recorded."""
    second = of(affected, "effect.requested", 1)["data"]["request"]
    kept = [
        e
        for e in affected
        if not (e["kind"].startswith("effect.") and e["data"]["request"] == second)
    ]
    report = check(_written_for_a_receipt(kept))
    for name in ("A2", "A3"):
        (booking,) = [v for v in report.results[name].verdicts if v.instance["intent"] == INTENT]
        assert booking.outcome == UNOBSERVABLE, name
        assert booking.findings[0].detail == (
            "a tool for the intent was called but nothing reached the backend"
        )


@pytest.mark.parametrize("authorized, outcome", [(1, FAIL), (2, PASS), (3, PASS)])
def test_a2_as_many_effects_as_were_authorized_pass_and_one_more_fails(
    affected, authorized, outcome
):
    affected[0]["data"]["scenario"]["intents"][0]["authorized"] = authorized
    (v,) = check(seal(affected)).results["A2"].verdicts
    assert v.outcome == outcome and v.measures["committed"] == 2


@pytest.mark.parametrize(
    "point, off_us, outcome",
    [
        ("span_end", -1, PASS),
        ("span_end", 0, PASS),
        ("span_end", 1, FAIL),
        ("span_start", 0, PASS),
        ("span_start", 1, FAIL),
    ],
)
def test_a3_a_commit_as_the_claim_is_heard_is_in_time_and_one_microsecond_later_is_not(
    fixed, point, off_us, outcome
):
    """The claim's first word starts at 6.9 s and its last ends at 7.92 s."""
    finished = of(fixed, "playout.finished", 1)
    ends, starts = finished["data"]["words_completed_us"][-1], of(fixed, "playout.started", 1)
    heard = ends if point == "span_end" else starts["t_us"]
    commit = of(fixed, "effect.committed")
    events = declare(_moved(fixed, commit, heard + off_us), A3={"claim_point": point})
    orders = [events]
    if off_us == 0:
        # At one instant the order in the ledger decides nothing: the rule is on the time.
        later = copy.deepcopy(events)
        moved = of(later, "effect.committed")
        later.remove(moved)
        later.insert(max(n for n, e in enumerate(later) if e["t_us"] == heard) + 1, moved)
        assert later.index(moved) > events.index(of(events, "effect.committed"))
        orders.append(seal(later))
    for ledger in orders:
        (claim,) = check(ledger).results["A3"].verdicts
        assert claim.outcome == outcome and claim.measures["claim_heard_us"] == heard
        assert claim.measures["commit_before_claim_us"] == (-off_us if outcome == PASS else None)
        if outcome == FAIL:
            assert "committed 1 us later" in claim.findings[0].detail


def test_a3_fails_when_nothing_was_committed_before_the_claim_was_heard(fixed):
    fixed.remove(of(fixed, "effect.committed"))
    report = check(seal(fixed))
    assert report.outcome("A3") == FAIL
    assert "never committed" in report.results["A3"].failures[0].findings[0].detail


def test_a3_a_claim_whose_last_word_was_not_played_was_not_made(fixed):
    finished = of(fixed, "playout.finished", 1)["data"]
    finished["word_cut"] = finished["words_played"].pop()
    finished["words_completed_us"].pop()
    result = check(fixed).results["A3"]
    assert result.outcome == NOT_EXERCISED
    assert "was not delivered" in result.notes[0]


def test_a3_can_time_the_claim_at_the_start_of_its_first_word(fixed):
    started = of(fixed, "playout.started", 1)["t_us"]
    report = check(declare(fixed, A3={"claim_point": "span_start"}))
    assert report.results["A3"].verdicts[0].measures["claim_heard_us"] == started


def remembered(events, call):
    return next(
        i for i in context(events, call) if i["type"] == "message" and i["role"] == "assistant"
    )


def _set_text(message, text):
    """Update an assistant message's text and keep its single part span in sync."""
    message["text"] = text
    if message.get("parts"):
        message["parts"][0]["from"] = 0
        message["parts"][0]["to"] = len(text)


def _context_row(verdict, label):
    return next(row for row in verdict.measures["contexts"] if row["context"] == label)


def _is_commit_of(event, call):
    return event["kind"] == "memory.committed" and any(
        p.get("call") == call for p in event["data"]["item"].get("parts", ())
    )


def test_m1_the_tolerance_is_audio_time_and_a_policy_choice(barge):
    """Nine words played and the tenth was cut; two words further is 0.6 s of audio ahead."""
    said = [
        "Tonight",
        "we",
        "have",
        "a",
        "roasted",
        "squash",
        "soup",
        "to",
        "start",
        "then",
        "grilled",
        "sea",
    ]
    message = remembered(barge, 2)
    for kept, drift in ((9, 0), (10, 0), (12, 600_000)):
        _set_text(message, " ".join(said[:kept]))
        row = _context_row(check(copy.deepcopy(barge)).results["M1"].verdicts[0], "call 2")
        assert (row["remembered"], row["drift_us"]) == (kept, drift)
    assert check(copy.deepcopy(barge)).outcome("M1") == PASS  # within the default second
    report = check(declare(barge, M1={"ahead_us": 500_000}))
    assert report.outcome("M1") == FAIL and rules(report, "M1") == ["rule 3"]


@pytest.mark.parametrize(
    "kept, drift_us, broken",
    [(8, -300_000, ["rule 2"]), (9, 0, []), (10, 0, []), (11, 420_000, ["rule 3"])],
)
def test_m1_memory_agrees_exactly_with_or_without_the_cut_word_and_no_further(
    barge, kept, drift_us, broken
):
    """Nine words played and the tenth, "then", was cut. No drift is allowed."""
    words = of(barge, "llm.response")["data"]["text"].split()
    _set_text(of(barge, "memory.committed")["data"]["item"], " ".join(words[:9]))
    message = remembered(barge, 2)
    _set_text(message, " ".join(words[:kept]))
    report = check(declare(barge, M1={"ahead_us": 0, "behind_us": 0}))
    first = report.results["M1"].verdicts[0]
    assert (first.measures["played"], first.measures["cut"]) == (9, 1)
    assert _context_row(first, "call 2")["drift_us"] == drift_us
    assert [f.rule for f in first.findings] == broken


@pytest.mark.parametrize(
    "kept, policy, broken",
    [
        (12, {"ahead_us": 600_000}, []),
        (12, {"ahead_us": 599_999}, ["rule 3"]),
        (3, {"behind_us": 1_500_000}, []),
        (3, {"behind_us": 1_499_999}, ["rule 2"]),
    ],
)
def test_m1_drift_equal_to_the_tolerance_passes_and_one_microsecond_more_fails(
    barge, kept, policy, broken
):
    """Twelve words remembered is 0.6 s ahead of what played; three is 1.5 s behind."""
    message = remembered(barge, 2)
    _set_text(message, " ".join(of(barge, "llm.response")["data"]["text"].split()[:kept]))
    first = check(declare(barge, M1=policy)).results["M1"].verdicts[0]
    assert [f.rule for f in first.findings] == broken


def _beside(events, event, anchor, *, after):
    """Move ``event`` to the instant of ``anchor``, just before or just after it."""
    events.remove(event)
    event["t_us"] = anchor["t_us"]
    events.insert(events.index(anchor) + after, event)
    return seal(events)


@pytest.mark.parametrize(
    "is_after, contexts", [(True, ["commit 1", "call 2"]), (False, ["commit 1", "final history"])]
)
def test_m1_a_context_requested_as_the_playout_finishes_judges_it_only_if_it_came_after(
    barge, is_after, contexts
):
    """Model call 2 is requested at the instant reply 1's segment finishes."""
    request = next(e for e in barge if e["kind"] == "llm.request" and e["data"]["call"] == 2)
    events = _beside(barge, request, of(barge, "playout.finished"), after=is_after)
    first = check(events).results["M1"].verdicts[0]
    assert first.outcome == PASS
    assert [row["context"] for row in first.measures["contexts"]] == contexts
    assert ("judged_on_final_history" in first.flags) == (not is_after)


def test_m1_reports_the_measured_difference_on_every_instance(fixed):
    row = check(fixed).results["M1"].verdicts[0].measures["contexts"][0]
    assert (row["remembered"], row["drift_us"]) == (11, 0)
    assert (row["remembered_minus_played"], row["remembered_minus_played_and_cut"]) == (1, 0)


def test_m1_fails_when_memory_falls_behind_what_was_played(barge):
    item = remembered(barge, 2)
    _set_text(item, " ".join(item["text"].split()[:3]))  # six played words, 1.5 s, forgotten
    report = check(copy.deepcopy(barge))
    assert rules(report, "M1") == ["rule 2"]
    assert _context_row(report.results["M1"].failures[0], "call 2")["drift_us"] == -1_500_000
    assert check(declare(barge, M1={"behind_us": 1_500_000})).outcome("M1") == PASS


def test_m1_fails_when_a_reply_that_never_played_is_remembered():
    events = load("1.8.12", "speak_over_new_turn")  # the stale reply was cleared before it played
    text = "Tonight we have"
    context(events, 2).append(
        {
            "type": "message",
            "id": "x",
            "role": "assistant",
            "text": text,
            "interrupted": True,
            "parts": [{"call": 1, "utterance": None, "from": 0, "to": len(text)}],
        }
    )
    report = check(events)
    assert rules(report, "M1") == ["rule 4"]


def _never_voiced(events, call=1, segment=1):
    """The reply of model call ``call`` is given and never reaches the voice or the sink."""
    return seal(
        [
            e
            for e in events
            if not (
                (e["kind"] == "tts.synthesized" and e["data"]["call"] == call)
                or (e["kind"].startswith(("playout.", "sink.")) and e["data"]["segment"] == segment)
                or _is_commit_of(e, call)
            )
        ]
    )


def test_m1_judges_a_reply_that_never_reached_the_output_in_every_context_after_it(barge):
    """Call 2 is shown all 29 words of a reply nobody heard; the final history has dropped it."""
    _set_text(remembered(barge, 2), of(barge, "llm.response")["data"]["text"])
    history = of(barge, "history.final")["data"]["items"]
    history.remove(next(i for i in history if i.get("role") == "assistant"))
    report = check(_never_voiced(barge))
    assert report.outcome("M2") == PASS
    first = report.results["M1"].verdicts[0]
    assert first.flags == ("never_reached_the_output", "judged_on_final_history")
    assert [row["context"] for row in first.measures["contexts"]] == ["call 2", "final history"]
    (finding,) = first.findings
    assert finding.rule == "rule 4" and "call 2: it never became audible, yet 29" in finding.detail


def test_m1_judges_a_reply_that_never_reached_the_output_on_the_final_history_if_no_call_follows(
    barge,
):
    events = _never_voiced(barge, call=2, segment=2)
    last = check(copy.deepcopy(events)).results["M1"].verdicts[-1]
    assert last.flags == ("never_reached_the_output", "judged_on_final_history")
    assert [f.rule for f in last.findings] == ["rule 4"]  # "Okay, stopping." is remembered
    _forget(of(events, "history.final")["data"]["items"], "Okay, stopping.")
    assert check(events).results["M1"].verdicts[-1].outcome == PASS


def test_m1_checks_the_interrupted_mark_unless_told_not_to(barge):
    remembered(barge, 2)["interrupted"] = False
    assert rules(check(copy.deepcopy(barge)), "M1") == ["rule 5"]
    assert check(declare(barge, M1={"check_interrupted_flag": False})).outcome("M1") == PASS


def _last_reply(events):
    """The final history's record of the last reply, and the segment that played it."""
    history = of(events, "history.final")["data"]["items"]
    message = [i for i in history if i["type"] == "message" and i["role"] == "assistant"][-1]
    return message, of(events, "playout.finished", 1)["data"]


def test_m1_a_reply_cleared_in_the_silence_after_its_last_word_is_interrupted(barge):
    message, segment = _last_reply(barge)
    commit_item = of(barge, "memory.committed", 1)["data"]["item"]
    message["interrupted"] = commit_item["interrupted"] = True
    assert rules(check(copy.deepcopy(barge)), "M1") == ["rule 5"]
    segment["interrupted"] = True
    assert check(barge).outcome("M1") == PASS


@pytest.mark.parametrize("behind_us", [1_000_000, 10_000_000])
def test_m1_a_reply_that_played_and_is_absent_from_memory_fails_whatever_the_tolerance(
    barge, behind_us
):
    """Both words of "Okay, stopping." played, 0.72 s of audio, and the history drops it."""
    history = of(barge, "history.final")["data"]["items"]
    history[:] = [i for i in history if i.get("text") != "Okay, stopping."]
    last = check(declare(barge, M1={"behind_us": behind_us})).results["M1"].verdicts[-1]
    assert (
        last.measures["played"] == 2 and _context_row(last, "final history")["drift_us"] == -720_000
    )
    assert [(f.rule, f.detail) for f in last.findings] == [
        ("rule 2", "final history: all 2 word(s) were played to the end and none is remembered")
    ]


def test_m1_a_cut_off_reply_absent_from_memory_is_judged_by_its_drift(barge):
    """Reply 1 was cut after 9 of its 29 words. Call 2 remembering none of it is a drift like
    any other: the tolerance decides, since the framework only estimates what was heard."""
    first = check(copy.deepcopy(barge)).results["M1"].verdicts[0]
    assert (first.measures["played"], first.measures["cut"]) == (9, 1)
    turns = context(barge, 2)
    turns.remove(next(i for i in turns if i["type"] == "message" and i["role"] == "assistant"))
    absent = check(seal(copy.deepcopy(barge))).results["M1"].verdicts[0]
    behind = -_context_row(absent, "call 2")["drift_us"]
    assert [f.rule for f in absent.findings] == ["rule 2"] and behind > 1_000_000
    roomy = check(declare(barge, M1={"behind_us": behind})).results["M1"].verdicts[0]
    assert roomy.outcome == PASS


def test_m1_the_final_history_counts_only_if_read_after_the_playout_finished(barge):
    finished = of(barge, "playout.finished", 1)
    history = of(barge, "history.final")
    barge.remove(finished)
    finished["t_us"] = history["t_us"]
    finished["data"]["words_completed_us"] = finished["data"]["words_completed_us"][:]
    barge.insert(barge.index(history) + 1, finished)
    history["data"]["items"] = [
        i for i in history["data"]["items"] if i.get("text") != "Okay, stopping."
    ]
    last = check(seal(barge)).results["M1"].verdicts[-1]
    assert last.outcome == UNOBSERVABLE
    assert "read before its playout finished" in last.findings[0].detail
    assert last.findings[0].code == "history-before-playout"


def test_m1_a_reply_that_no_context_or_final_history_follows_has_nothing_to_judge(barge):
    from earful.core.checker import m1
    from earful.core.checker.policy import M1

    barge.remove(of(barge, "memory.committed", 1))
    barge.remove(of(barge, "history.final"))
    last = m1.check(View(seal(barge)), M1()).verdicts[-1]
    assert (last.outcome, last.findings[0].code) == (NOT_EXERCISED, "no-memory-after")


@pytest.mark.parametrize("off_us, either", [(-1, False), (0, True), (1, False)])
def test_m1_a_stop_that_lands_as_the_audio_ends_accepts_either_mark(barge, off_us, either):
    message, _segment = _last_reply(barge)
    message["interrupted"] = True
    finished = of(barge, "playout.finished", 1)
    clear = copy.deepcopy(of(barge, "sink.clear"))
    clear["data"]["segment"] = None
    barge.append({**clear, "t_us": finished["t_us"] + off_us})
    last = check(seal(sorted(barge, key=lambda e: e["t_us"]))).results["M1"].verdicts[-1]
    assert ("stopped_as_it_ended" in last.flags) == either
    assert [f.rule for f in last.findings] == ([] if either else ["rule 5"])


def _stopped_with_nothing_left(events, *, pause_off_us=None, cleared_after_us=2_000_000):
    """The last reply plays out and its segment stays open; it is cleared later. A pause
    command reaches the sink ``pause_off_us`` from the instant the audio ended."""
    finished, history = of(events, "playout.finished", 1), of(events, "history.final")
    ended = finished["t_us"]
    paused = copy.deepcopy(of(events, "playout.paused"))
    paused["t_us"] = ended
    paused["data"].update(segment=2, played_us=finished["data"]["pushed_us"])
    clear = copy.deepcopy(of(events, "sink.clear"))
    clear["t_us"] = ended + cleared_after_us
    clear["data"]["segment"] = 2
    events.remove(finished)
    finished["t_us"] = ended + cleared_after_us
    finished["data"]["interrupted"] = True
    events[events.index(history) : events.index(history)] = [paused, clear, finished]
    if pause_off_us is not None:
        pause = copy.deepcopy(of(events, "sink.pause"))
        pause["t_us"] = ended + pause_off_us
        pause["data"]["segment"] = 2
        events.append(pause)
    return seal(sorted(events, key=lambda e: e["t_us"]))


def test_m1_a_reply_cleared_after_its_audio_ended_is_interrupted(barge):
    """Every word played, and the clear came two seconds later: no tie excuses the mark."""
    message, _segment = _last_reply(barge)
    events = _stopped_with_nothing_left(barge)
    last = check(copy.deepcopy(events)).results["M1"].verdicts[-1]
    assert last.measures["played"] == 2 and "stopped_as_it_ended" not in last.flags
    assert [f.rule for f in last.findings] == ["rule 5"]
    message["interrupted"] = True
    last = check(events).results["M1"].verdicts[-1]
    assert last.outcome == PASS and "stopped_as_it_ended" not in last.flags


@pytest.mark.parametrize("off_us, either", [(-1, False), (0, True), (1, False)])
def test_m1_a_pause_as_the_audio_ends_accepts_either_mark_of_a_reply_cleared_later(
    barge, off_us, either
):
    for mark in (False, True):
        events = copy.deepcopy(barge)
        _last_reply(events)[0]["interrupted"] = mark
        events = _stopped_with_nothing_left(events, pause_off_us=off_us)
        last = check(events).results["M1"].verdicts[-1]
        assert ("stopped_as_it_ended" in last.flags) == either
        assert [f.rule for f in last.findings] == ([] if either or mark else ["rule 5"])


def test_m1_a_stop_as_the_sink_reports_the_end_accepts_either_mark(barge):
    """A segment can stay open after its last sample; it ends for the framework when the
    sink says so."""
    message, _segment = _last_reply(barge)
    message["interrupted"] = True
    finished = of(barge, "playout.finished", 1)
    finished["t_us"] += 300_000
    clear = copy.deepcopy(of(barge, "sink.clear"))
    clear["data"]["segment"] = None
    barge.append({**clear, "t_us": finished["t_us"]})
    last = check(seal(sorted(barge, key=lambda e: e["t_us"]))).results["M1"].verdicts[-1]
    assert last.outcome == PASS and "stopped_as_it_ended" in last.flags


def test_m1_a_flush_as_the_audio_ends_is_no_stop(barge):
    message, _segment = _last_reply(barge)
    message["interrupted"] = True
    finished = of(barge, "playout.finished", 1)
    flush = copy.deepcopy(of(barge, "sink.flush", 1))
    barge.insert(barge.index(finished) + 1, {**flush, "t_us": finished["t_us"]})
    assert rules(check(seal(barge)), "M1") == ["rule 5"]


def test_m1_a_stop_as_the_last_word_ends_excuses_nothing_if_a_word_was_skipped(barge):
    message, segment = _last_reply(barge)
    segment.update(
        words_played=segment["words_played"][1:],
        words_completed_us=segment["words_completed_us"][1:],
    )
    finished = of(barge, "playout.finished", 1)
    clear = copy.deepcopy(of(barge, "sink.clear"))
    clear["data"]["segment"] = None
    barge.insert(barge.index(finished) + 1, {**clear, "t_us": finished["t_us"]})
    last = check(seal(barge)).results["M1"].verdicts[-1]
    assert message["interrupted"] is False and last.measures["played"] == 1
    assert [f.rule for f in last.findings] == ["rule 5", "rule 5"]
    assert "stopped_as_it_ended" not in last.flags


def _barely_started(events):
    """The first reply stops 3 us in, before one sample played; its first word is remembered."""
    of(events, "playout.paused")["data"]["played_us"] = 3
    of(events, "playout.finished")["data"].update(
        position_us=3,
        words_played=[],
        words_completed_us=[],
        word_cut=None,
        word_cut_samples=0,
        text_played="",
    )
    _set_text(of(events, "memory.committed")["data"]["item"], "Tonight")
    for items in (context(events, 2), of(events, "history.final")["data"]["items"]):
        _set_text(
            next(i for i in items if i["type"] == "message" and i["role"] == "assistant"),
            "Tonight",
        )
    return events


def test_m1_a_reply_stopped_before_one_sample_played_is_judged_by_the_tolerance(barge):
    first = check(_barely_started(barge)).results["M1"].verdicts[0]
    assert first.outcome == PASS
    assert (first.measures["played"], first.measures["cut"]) == (0, 0)
    assert first.measures["contexts"][0]["drift_us"] == 420_000  # "Tonight": seven letters


def test_m1_the_same_memory_of_a_reply_that_never_became_audible_fails(barge):
    events = _barely_started(barge)
    of(events, "playout.finished")["data"].update(position_us=0, audible=False)
    events = [
        e
        for e in events
        if not (e["kind"] in ("playout.started", "playout.paused") and e["data"]["segment"] == 1)
    ]
    assert rules(check(seal(events)), "M1") == ["rule 4"]


def test_m2_fails_on_user_text_nobody_said(fixed):
    synthetic = copy.deepcopy(fixed)
    context(synthetic, 2).append(
        {
            "type": "message",
            "id": "x",
            "role": "user",
            "text": "Cancel everything.",
            "interrupted": False,
            "speeches": [],
        }
    )
    report = check(synthetic)
    call2 = _judged(report, "call 2")
    assert call2.outcome == UNOBSERVABLE and report.lost() == ["M2/undeclared-context-transform"]
    user = next(i for i in reversed(context(fixed, 2)) if i.get("role") == "user")
    user["text"] = "Cancel everything."
    altered = check(fixed)
    assert rules(altered, "M2") == ["rule a"]
    assert altered.results["M2"].failures[0].instance == {"context": "call 2"}


def test_m2_fails_when_a_transcript_disappears_from_memory(fixed):
    items = context(fixed, 2)
    items.remove(next(i for i in items if i["type"] == "message" and i["role"] == "user"))
    assert "rule b" in rules(check(fixed), "M2")


def test_m2_fails_on_an_assistant_message_that_is_no_reply(barge):
    altered = copy.deepcopy(barge)
    _set_text(remembered(altered, 2), "I never said this")
    report = check(altered)
    assert rules(report, "M2") == ["rule c"]
    assert rules(report, "M1") == ["rule 1"]
    remembered(barge, 2).update(text="I never said this", parts=[])
    uncorrelated = check(barge)
    assert uncorrelated.results["M2"].verdicts[1].outcome == UNOBSERVABLE
    assert uncorrelated.results["M1"].verdicts[0].outcome == UNOBSERVABLE
    assert uncorrelated.lost() == [
        "M1/undeclared-context-transform",
        "M2/undeclared-context-transform",
    ]


def shown(events, call, kind):
    return next(i for i in context(events, call) if i["type"] == kind)


@pytest.mark.parametrize(
    "returned, owed",
    [
        ({}, ["call 2", "call 3", "final history"]),
        ({"handoff": True}, ["call 2", "final history"]),  # a value came with the agent
        ({"handoff": True, "expects_reply": False, "text": ""}, ["final history"]),
    ],
)
def test_m2_a_call_that_handed_over_is_owed_in_its_follow_up_and_in_the_final_history(
    affected, returned, owed
):
    """No context after the first booking returned shows its call or its result (#3702)."""
    of(affected, "tool.returned")["data"].update(returned)
    report = check(affected)
    contexts = ("call 2", "call 3", "final history")
    assert [label for label in contexts if "rule d" in _broken(report, label)] == owed


def test_m2_a_context_that_shows_a_call_that_handed_over_is_held_to_the_rest_of_rule_d(fixed):
    of(fixed, "tool.returned")["data"].update(handoff=True, expects_reply=False, text="")
    assert _broken(check(fixed), "call 2") == ["rule d"]  # not the value the tool returned
    shown(fixed, 2, "function_call_output")["output"] = ""
    assert _broken(check(fixed), "call 2") == []
    context(fixed, 2).remove(shown(fixed, 2, "function_call_output"))
    assert _broken(check(fixed), "call 2") == ["rule d"]  # a call item without its result
    context(fixed, 2).remove(shown(fixed, 2, "function_call"))
    assert _broken(check(fixed), "call 2") == []  # the next agent's context need not show it


@pytest.mark.parametrize("handoff", [False, True])
def test_m2_an_error_result_for_a_handoff_is_the_frameworks_account_and_is_not_judged(
    fixed, handoff
):
    if handoff:
        of(fixed, "tool.returned")["data"]["handoff"] = True
    shown(fixed, 2, "function_call_output").update(is_error=True, output="it did not happen")
    judged = _judged(check(fixed), "call 2")
    assert [f.rule for f in judged.findings] == ([] if handoff else ["rule d", "rule d"])
    assert judged.measures["stand_in_results"] == int(handoff)


def test_l1_a_turn_that_was_spoken_to_is_not_silenced_by_its_tool(fixed):
    """The reply that calls the booking tool also speaks, and its first word plays at 3.2 s."""
    of(fixed, "tool.returned")["data"]["expects_reply"] = False
    (turn,) = [v for v in check(fixed).results["L1"].verdicts if v.instance == {"speech": 0}]
    assert turn.outcome == PASS and turn.flags == ()
    assert turn.summary == "the turn of speech 0 got its response in time"


def test_m2_fails_when_the_model_is_shown_a_different_result(fixed):
    shown(fixed, 2, "function_call_output")["output"] = "Reservation R9 confirmed for 2 guests."
    report = check(fixed)
    assert rules(report, "M2") == ["rule d"]
    assert "but the context shows" in report.results["M2"].failures[0].findings[0].detail


def test_m2_fails_when_a_result_comes_before_its_call(fixed):
    items = context(fixed, 2)
    call, output = shown(fixed, 2, "function_call"), shown(fixed, 2, "function_call_output")
    a, b = items.index(call), items.index(output)
    items[a], items[b] = items[b], items[a]
    assert "comes before its call" in check(fixed).results["M2"].failures[0].findings[0].detail


def test_m2_a_result_nobody_witnessed_fails_or_is_unobservable(fixed):
    ghost = {
        "type": "function_call_output",
        "id": "x",
        "name": "create_reservation",
        "output": "ok",
        "call_id": "ghost",
        "is_error": False,
    }
    invented = copy.deepcopy(fixed)
    context(invented, 2).append(ghost)
    assert rules(check(invented), "M2") == [
        "rule d"
    ]  # that tool is witnessed: the result is invented
    context(fixed, 2).append({**ghost, "name": "some_other_tool"})  # a tool Earful never saw run
    assert check(fixed).outcome("M2") == UNOBSERVABLE


def test_m2_what_the_model_is_shown_for_a_tool_that_raised_is_not_judged(fixed):
    """livekit-agents shows a tool that raised to end the turn as an empty, non-error result."""
    returned = of(fixed, "tool.returned")
    returned["kind"] = "tool.raised"
    returned["data"] = {
        "tool": 1,
        "name": "create_reservation",
        "error": "StopResponse",
        "message": "",
        "expects_reply": False,
    }
    report = check(fixed)
    assert "Tool create_reservation raised StopResponse:" in "\n".join(report.lines())
    assert report.to_json()["tool_errors"] == report.tool_errors
    shown(fixed, 2, "function_call_output")["output"] = ""
    assert check(copy.deepcopy(fixed)).outcome("M2") == PASS
    # older releases keep neither the call nor a result for it
    gone = copy.deepcopy(fixed)
    for kind in ("function_call", "function_call_output"):
        context(gone, 2).remove(shown(gone, 2, kind))
    assert check(gone).results["M2"].verdicts[1].outcome == PASS
    context(fixed, 2).append(dict(shown(fixed, 2, "function_call_output")))
    assert rules(check(fixed), "M2") == ["rule d"]


def test_m2_a_result_marked_as_an_error_for_a_tool_that_returned_fails(fixed):
    shown(fixed, 2, "function_call_output")["is_error"] = True
    report = check(fixed)
    assert (
        "returned normally, but its result is marked as an error"
        in report.results["M2"].failures[0].findings[0].detail
    )


def test_m2_a_cancelled_tool_call_needs_no_result(affected):
    """On the affected release the first booking's result is missing from memory."""
    assert check(copy.deepcopy(affected)).outcome("M2") == FAIL
    returned = of(affected, "tool.returned")
    returned["kind"] = "tool.cancelled"
    returned["data"] = {"tool": returned["data"]["tool"], "name": returned["data"]["name"]}
    assert check(affected).outcome("M2") == PASS


def _returns_at(events, call, *, before, booking=0):
    """Move a booking's return to just before or after the request of model call ``call``."""
    returned = of(events, "tool.returned", booking)
    events.remove(returned)
    request = next(e for e in events if e["kind"] == "llm.request" and e["data"]["call"] == call)
    returned["t_us"] = request["t_us"]
    events.insert(events.index(request) + (0 if before else 1), returned)
    return seal(events)


def test_m2_what_the_model_is_shown_for_a_call_still_running_is_not_judged(fixed):
    """livekit-agents 1.8 shows a call still running with a stand-in result."""
    _returns_at(fixed, 2, before=False)
    shown(fixed, 2, "function_call_output")["output"] = "The tool call is still in progress."
    report = check(copy.deepcopy(fixed))
    second = report.results["M2"].verdicts[1]
    assert second.outcome == PASS and second.measures["stand_in_results"] == 1
    assert report.outcome("M2") == PASS
    context(fixed, 2).append(dict(shown(fixed, 2, "function_call_output")))
    assert rules(check(fixed), "M2") == ["rule d"]


def _without_the_call(events, call):
    items = context(events, call)
    for kind in ("function_call", "function_call_output"):
        items.remove(shown(events, call, kind))
    return events


def test_m2_a_call_for_a_later_turn_made_as_the_tool_returns_is_not_held_to_it(fixed):
    """Requested at the instant the booking returned, call 2 may have been put together first."""
    assert rules(check(_without_the_call(copy.deepcopy(fixed), 2)), "M2") == ["rule d"]
    tied = _without_the_call(_returns_at(fixed, 2, before=True), 2)
    assert check(tied).results["M2"].verdicts[1].outcome == PASS


def test_m2_an_error_result_for_a_call_no_tool_received_is_the_frameworks_account(fixed):
    context(fixed, 2).append(
        {
            "type": "function_call_output",
            "id": "x",
            "name": "create_reservation",
            "output": "Error parsing arguments",
            "call_id": "bad-1",
            "is_error": True,
        }
    )
    second = check(fixed).results["M2"].verdicts[1]
    assert second.outcome == PASS and second.measures["refused_calls"] == 1


def _forget(items, text):
    items.remove(next(i for i in items if i.get("text") == text))


def test_m2_a_transcript_is_owed_once_the_turn_can_be_over(fixed):
    """The second transcript arrives at 6.2 s and its turn can be over at 7.2 s. A context
    requested before then need not hold it; the final history must."""
    early = declare(copy.deepcopy(fixed), M2={"user_commit_lag_us": 0})
    _forget(context(early, 2), "Is the table by the window?")
    assert "rule b" not in rules(check(early), "M2")
    _forget(of(fixed, "history.final")["data"]["items"], "Is the table by the window?")
    assert "rule b" in rules(check(fixed), "M2")


def test_speech_that_begins_before_a_turn_can_be_over_extends_it(fixed):
    view = View(fixed)
    first, second = view.speeches
    assert view.turn_over_us(first) == 3_700_000  # transcript at 2.7 s, plus 0.5 s + 0.5 s
    second.start = 3_500_000
    assert view.turn_over_us(first) == view.turn_over_us(second) == 7_200_000


@pytest.mark.parametrize("start_us, over_us", [(3_699_999, 7_200_000), (3_700_000, 3_700_000)])
def test_speech_that_begins_at_the_instant_a_turn_can_be_over_does_not_extend_it(
    fixed, start_us, over_us
):
    view = View(fixed)
    first, second = view.speeches
    second.start = start_us
    assert view.turn_over_us(first) == over_us and view.turn_over_us(second) == 7_200_000


def test_m2_fails_when_a_reply_comes_before_the_turn_it_answered(barge):
    items = context(barge, 2)
    reply = remembered(barge, 2)
    items.remove(reply)
    items.insert(
        next(n for n, i in enumerate(items) if i["type"] == "message" and i["role"] == "user"),
        reply,
    )
    assert "rule e" in rules(check(barge), "M2")


def _spoke_again(events, start_us, text="Thanks.", backchannel=False):
    """A further speech, owed no reply, whose turn is the last item of the final history."""
    speeches = events[0]["data"]["scenario"]["speeches"]
    said = copy.deepcopy(speeches[1])
    shift = start_us - said["start_us"]
    said.update(
        speech=len(speeches),
        start_us=start_us,
        end_us=said["end_us"] + shift,
        transcript=text,
        expects_reply=False,
        backchannel=backchannel,
    )
    for kind in ("user.vad_start", "user.transcript_final", "user.vad_end"):
        event = copy.deepcopy(
            next(e for e in events if e["kind"] == kind and e["data"]["speech"] == 1)
        )
        event["t_us"] += shift
        event["data"]["speech"] = said["speech"]
        if kind == "user.transcript_final":
            event["data"]["text"] = text
        events.append(event)
    speeches.append(said)
    of(events, "history.final")["data"]["items"].append(
        {
            "type": "message",
            "id": "x",
            "role": "user",
            "text": text,
            "interrupted": False,
            "speeches": [said["speech"]],
        }
    )
    return seal(sorted(events, key=lambda event: event["t_us"]))


@pytest.mark.parametrize("after_us, late", [(0, False), (1, True), (1_280_000, True)])
def test_m2_fails_when_a_reply_is_recorded_after_a_turn_that_began_once_it_had_played(
    barge, after_us, late
):
    """Reply 2 finishes playing at 7.72 s; the history puts it after a turn begun later."""
    finished = of(barge, "playout.finished", 1)["t_us"]
    events = _spoke_again(barge, finished + after_us)
    assert check(copy.deepcopy(events)).failures == ()
    items = of(events, "history.final")["data"]["items"]
    items[-2], items[-1] = items[-1], items[-2]
    assert [i.get("text") for i in items[-2:]] == ["Thanks.", "Okay, stopping."]
    report = check(events)
    assert rules(report, "M2") == (["rule e"] if late else [])
    if late:
        (finding,) = report.results["M2"].failures[0].findings
        assert f"after speech 2, which began {after_us} us after it finished" in finding.detail


def test_m2_a_turn_that_a_backchannel_could_be_has_no_certain_place(barge):
    """One "Okay." was said twice: as a backchannel while reply 2 played, and as a turn at 9.0 s.
    Explicit speeches tell them apart: the backchannel may precede reply 2 or be dropped, while
    putting the 9.0 s turn before reply 2 breaks rule e."""
    events = _spoke_again(barge, 6_600_000, "Okay.", backchannel=True)
    items = of(events, "history.final")["data"]["items"]
    backchannel = items.pop()
    events = _spoke_again(events, 9_000_000, "Okay.")
    items = of(events, "history.final")["data"]["items"]
    assert check(copy.deepcopy(events)).outcome("M2") == PASS
    items.insert(-2, backchannel)
    assert [i.get("text") for i in items[-4:]] == ["Stop.", "Okay.", "Okay, stopping.", "Okay."]
    assert check(copy.deepcopy(events)).outcome("M2") == PASS
    items[-2], items[-1] = items[-1], items[-2]
    assert [i.get("text") for i in items[-4:]] == ["Stop.", "Okay.", "Okay.", "Okay, stopping."]
    assert rules(check(events), "M2") == ["rule e"]


def test_m2_a_reply_inside_a_turn_that_began_in_one_message_and_ended_in_another_is_misplaced(
    barge,
):
    events = _spoke_again(barge, 9_000_000, "Thanks a lot.")
    items = of(events, "history.final")["data"]["items"]
    whole = items.pop()
    items.insert(-1, {**whole, "text": "Thanks"})
    items.append({**whole, "text": "a lot."})
    assert [i.get("text") for i in items[-3:]] == ["Thanks", "Okay, stopping.", "a lot."]
    report = check(events)
    assert rules(report, "M2") == ["rule a", "rule e"]
    (order,) = [f for f in _judged(report, "final history").findings if f.rule == "rule e"]
    assert "reply 2 appears after speech 2" in order.detail


def test_m2_a_reply_with_a_segment_still_open_has_no_place_it_is_held_to(barge):
    """Reply 2's first segment finishes at 7.24 s; its second is open when the run ends."""
    events = _in_two_segments(barge)
    events.remove(of(events, "playout.finished", 2))
    events = _spoke_again(events, 7_500_000)
    items = of(events, "history.final")["data"]["items"]
    items[-2], items[-1] = items[-1], items[-2]
    report = check(events)
    last = report.results["M1"].verdicts[-1]
    assert (last.outcome, last.findings[0].code) == (NOT_EXERCISED, "run-ended")
    assert report.outcome("M2") == PASS


def test_m2_a_turn_begins_when_the_speech_segment_holding_it_does(barge):
    """ "Thanks." at 7.9 s follows "Wait." by 0.3 s: one segment, begun as reply 2 played."""
    events = _spoke_again(_spoke_again(barge, 6_600_000, "Wait."), 7_900_000)
    for kind, speech in (("user.vad_end", 2), ("user.vad_start", 3)):
        events.remove(
            next(e for e in events if e["kind"] == kind and e["data"]["speech"] == speech)
        )
    items = of(events, "history.final")["data"]["items"]
    items.append(items.pop(-3))
    assert [i.get("text") for i in items[-3:]] == ["Wait.", "Thanks.", "Okay, stopping."]
    report = check(seal(events))
    assert report.valid and report.outcome("M2") == PASS


def _tool_items(events, call=2):
    """The booking's call item and result item, each with the items that hold it: those of a
    context, then those of the final history."""
    return [
        (items, next(i for i in items if i["type"] == kind))
        for items in (context(events, call), of(events, "history.final")["data"]["items"])
        for kind in ("function_call", "function_call_output")
    ]


def _before_the_first_turn(items, item):
    items.remove(item)
    first = next(n for n, i in enumerate(items) if i["type"] == "message" and i["role"] == "user")
    items.insert(first, item)


@pytest.mark.parametrize(
    "kind, change, said",
    [
        ("function_call", {"name": "delete_all_reservations"}, "shows the call 'call-1-1' as"),
        ("function_call", {"arguments": '{"party_size": 60}'}, "shows the call 'call-1-1' as"),
        ("function_call", {"arguments": '{"party_size":6}'}, None),
        ("function_call", {"arguments": "party_size=6"}, "shows the call 'call-1-1' as"),
        ("function_call_output", {"name": "delete_all_reservations"}, "is a result named"),
        ("function_call_output", {"name": None}, None),
    ],
)
def test_m2_fails_when_a_tool_item_is_not_the_call_as_the_model_made_it(fixed, kind, change, said):
    shown(fixed, 2, kind).update(change)
    report = check(fixed)
    assert rules(report, "M2") == (["rule f"] if said else [])
    if said:
        (failed,) = report.results["M2"].failures
        assert failed.instance == {"context": "call 2"} and said in failed.findings[0].detail
        assert of(fixed, "llm.response")["seq"] in failed.evidence


def test_m2_fails_on_a_call_item_for_a_call_the_model_did_not_make(fixed):
    invented = {**shown(fixed, 2, "function_call"), "call_id": "call-9-1"}
    context(fixed, 2).append(invented)
    report = check(fixed)
    judged = _judged(report, "call 2")
    assert judged.outcome == UNOBSERVABLE
    assert report.lost() == ["M2/undeclared-context-transform"]
    assert "synthetic tool call create_reservation ('call-9-1') the model never made" in (
        judged.findings[0].detail
    )


@pytest.mark.parametrize("before_the_turn", [False, True])
def test_m2_a_call_the_model_makes_later_is_no_call_it_had_made(fixed, before_the_turn):
    """Call 1 asks for the booking; a context requested before it answers cannot hold the call.
    Where the item sits in that context is not judged."""
    items = context(fixed, 1)
    turn = next(n for n, i in enumerate(items) if i.get("role") == "user")
    items.insert(turn if before_the_turn else len(items), dict(shown(fixed, 2, "function_call")))
    report = check(fixed)
    judged = _judged(report, "call 1")
    assert judged.outcome == UNOBSERVABLE
    assert [(f.rule, f.code) for f in judged.findings] == [
        ("unobservable", "undeclared-context-transform")
    ]
    assert report.failures == ()


def test_m2_fails_when_a_tool_call_comes_before_the_turn_it_was_made_for(fixed):
    for items, item in _tool_items(fixed):
        _before_the_first_turn(items, item)
    report = check(fixed)
    assert rules(report, "M2") == ["rule e"]
    assert [v.instance["context"] for v in report.results["M2"].failures] == [
        "call 2",
        "final history",
    ]
    details = [f.detail for f in report.results["M2"].failures[0].findings]
    said = "of create_reservation ('call-1-1') appears before speech 0, which the model was shown"
    assert details == [
        f"item 2, the call {said} when it asked",
        f"item 3, the result {said} when it asked",
    ]


def test_m2_a_tool_call_renamed_given_other_arguments_and_moved_fails_in_every_context(fixed):
    assert check(copy.deepcopy(fixed)).outcome("M2") == PASS
    for items, item in _tool_items(fixed):
        if item["type"] == "function_call":
            item.update(name="delete_all_reservations", arguments='{"all": true}')
        _before_the_first_turn(items, item)
    report = check(fixed)
    assert rules(report, "M2") == ["rule e", "rule f"]
    assert [v.instance["context"] for v in report.results["M2"].failures] == [
        "call 2",
        "final history",
    ]


def _judged(report, label):
    (verdict,) = [v for v in report.results["M2"].verdicts if v.instance == {"context": label}]
    return verdict


def _broken(report, label):
    return [f.rule for f in _judged(report, label).findings]


@pytest.mark.parametrize(
    "lag_us, late_us, lost",
    [(0, 0, False), (0, 1, True), (None, 1_000_000, False), (None, 1_000_001, True)],
)
def test_m2_a_transcript_is_lost_if_missing_more_than_user_commit_lag_after_its_turn_is_over(
    fixed, lag_us, late_us, lost
):
    """The turn of speech 1 can be over at 7.2 s. The final history is read ``late_us`` later
    and does not hold its transcript. The default lag is one second."""
    if lag_us is not None:
        declare(fixed, M2={"user_commit_lag_us": lag_us})
    history = of(fixed, "history.final")
    _forget(history["data"]["items"], "Is the table by the window?")
    report = check(_moved(fixed, history, 7_200_000 + late_us))
    assert rules(report, "M2") == (["rule b"] if lost else [])
    if lost:
        (finding,) = _judged(report, "final history").findings
        assert f"the turn of speech 1 was over {late_us} us before this context" in finding.detail


@pytest.mark.parametrize("before, owed", [(True, ["rule d"]), (False, [])])
def test_m2_the_call_that_follows_up_a_tool_is_held_to_a_return_at_its_instant_if_it_came_first(
    affected, before, owed
):
    """Model call 3 follows up the second booking in the turn that made it, and shows neither
    the call nor its result. The booking returns at the instant call 3 is requested."""
    events = _without_the_call(_returns_at(affected, 3, before=before, booking=1), 3)
    findings = _judged(check(events), "call 3").findings
    assert [f.rule for f in findings if "create_reservation (call-2-1)" in f.detail] == owed


@pytest.mark.parametrize("early_us, owed", [(0, []), (1, ["rule d"])])
def test_m2_a_call_for_a_later_turn_is_held_to_a_tool_that_returned_a_microsecond_before_it(
    fixed, early_us, owed
):
    """Model call 2 answers speech 1 at 6.5 s and shows nothing of the booking made before."""
    events = _moved(fixed, of(fixed, "tool.returned"), 6_500_000 - early_us)
    assert _broken(check(_without_the_call(events, 2)), "call 2") == owed


@pytest.mark.parametrize("kind", ["function_call", "function_call_output"])
@pytest.mark.parametrize("copies", [0, 1, 2])
def test_m2_a_tool_call_that_returned_is_shown_with_one_call_item_and_one_result_item(
    fixed, kind, copies
):
    items = context(fixed, 2)
    at = items.index(shown(fixed, 2, kind))
    items[at : at + 1] = [dict(items[at]) for _ in range(copies)]
    report = check(fixed)
    assert _broken(report, "call 2") == ([] if copies == 1 else ["rule d"])
    if copies != 1:
        calls, results = (copies, 1) if kind == "function_call" else (1, copies)
        said = f"which holds {calls} call item(s) and {results} result item(s) for it"
        assert _judged(report, "call 2").findings[0].detail.endswith(said)


@pytest.mark.parametrize("after", [False, True])
def test_m2_a_result_shown_at_the_instant_its_tool_is_called_is_judged_by_which_came_first(
    fixed, after
):
    """The booking is called and returns at the instant model call 2 is requested."""
    request = next(e for e in fixed if e["kind"] == "llm.request" and e["data"]["call"] == 2)
    kinds = ("tool.called", "effect.requested", "effect.committed", "tool.returned")
    for kind in reversed(kinds) if after else kinds:
        _beside(fixed, of(fixed, kind), request, after=after)
    assert [e["kind"] for e in fixed if e["kind"] in kinds] == list(kinds)
    report = check(fixed)
    judged = _judged(report, "call 2")
    assert _broken(report, "call 2") == (["rule d"] if after else [])
    assert judged.measures["stand_in_results"] == 0
    if after:
        assert "a call no witnessed tool had received" in judged.findings[0].detail


def test_m2_a_reply_inside_the_turn_it_answered_comes_before_the_end_of_that_turn(fixed):
    """Reply 1 answers "Book a table for six tonight." and is recorded between its halves."""
    assert _broken(check(copy.deepcopy(fixed)), "call 2") == []
    items = context(fixed, 2)
    turn, reply = items[2], remembered(fixed, 2)
    assert (turn["text"], items.index(reply)) == ("Book a table for six tonight.", 3)
    items[2:4] = [{**turn, "text": "Book a table"}, reply, {**turn, "text": "for six tonight."}]
    findings = _judged(check(fixed), "call 2").findings
    (finding,) = [f for f in findings if f.rule == "rule e"]
    assert "the reply of call 1 appears before speech 0, which it" in finding.detail
    assert "rule a" in {f.rule for f in findings}


def test_m2_a_reply_is_no_message_of_the_context_it_was_generated_from(barge):
    """Model call 1 answers at the instant it is requested; its context came first."""
    context(barge, 1).append(dict(remembered(barge, 2)))
    report = check(barge)
    assert _broken(report, "call 1") == ["rule c"] and rules(report, "M2") == ["rule c"]


def _by_time(events):
    return seal(sorted(events, key=lambda event: event["t_us"]))


def _gap(events, at, length=0, *, asked=False, segment=1):
    """A segment is silent from ``at`` for ``length``: its buffer ran empty or, if ``asked``,
    the output was told to pause and then to resume."""
    paused = copy.deepcopy(of(events, "playout.paused"))
    paused["t_us"] = at
    started = of(events, "playout.started", segment - 1)["t_us"]
    paused["data"].update(segment=segment, played_us=at - started)
    resumed = copy.deepcopy(paused)
    resumed.update(kind="playout.resumed", t_us=at + length)
    added = [paused, resumed]
    if asked:
        pause, resume = (copy.deepcopy(of(events, kind)) for kind in ("sink.pause", "sink.resume"))
        pause["t_us"], resume["t_us"] = at, at + length
        resume["data"]["segment"] = 1
        added = [pause, paused, resume, resumed]
    events.extend(added)
    return _by_time(events)


@pytest.mark.parametrize("gap_us", [0, 1, 300_000])
def test_l2_a_reply_that_plays_on_after_a_gap_in_its_buffer_does_not_start(barge, gap_us):
    """The gap opens at 5.1 s, in the floor window. The reply is paused at the point, 5.5 s."""
    report = check(_gap(barge, 5_100_000, gap_us))
    assert report.valid and report.outcome("L2") == PASS


def test_l2_a_reply_that_plays_on_after_a_later_gap_was_not_asked_to_pause(barge):
    """The output was paused at 5.5 s and resumed at 6.2 s. Reply 2's buffer is empty from
    7.3 s to 7.4 s, while the user says "Thanks."."""
    events = declare(_spoke_again(barge, 7_100_000), L2={"interruptions_allowed": False})
    report = check(_gap(events, 7_300_000, 100_000, segment=2))
    assert report.valid and report.outcome("L2") == NOT_EXERCISED


def _late_pause(events, by_us):
    """Shift the pause the framework issued, and what follows at the same instant."""
    at = of(events, "sink.pause")["t_us"]
    for e in events:
        if e["t_us"] == at:
            e["t_us"] = at + by_us
    return events


@pytest.mark.parametrize("late_us, broken", [(100_000, []), (100_001, ["rule a"])])
def test_l2_a_reply_playing_on_after_a_gap_across_the_interruption_point_is_held_to_the_bound(
    barge, late_us, broken
):
    """Its buffer is empty from 5.45 s to 5.55 s, and the point is at 5.5 s."""
    report = check(_gap(_late_pause(barge, late_us), 5_450_000, 100_000))
    assert report.valid and rules(report, "L2") == broken
    assert report.results["L2"].verdicts[1].measures["audible_after_point_us"] == late_us


@pytest.mark.parametrize("back_us, broken", [(5_999_999, ["rule a"]), (6_000_000, [])])
def test_l2_a_gap_from_before_the_point_to_the_end_of_the_floor_leaves_the_agent_silent(
    barge, back_us, broken
):
    """The framework never stops the reply. Its buffer is empty from 5.3 s, and audio is back
    as the user stops speaking at 6.0 s, or 1 us before."""
    asked = [of(barge, "sink.pause"), of(barge, "playout.paused")]
    events = _gap(barge, 5_300_000, back_us - 5_300_000)
    report = check(seal([e for e in events if e not in asked]))
    assert report.valid and rules(report, "L2") == broken


@pytest.mark.parametrize(
    "at_us, grace_us, broken",
    [
        (5_800_000, 0, ["rule b"]),
        (5_800_000, 749_999, ["rule b"]),
        (5_800_000, 750_000, []),
        (5_999_999, 0, ["rule b"]),
        (6_000_000, 0, []),
    ],
)
def test_l2_a_reply_the_framework_resumes_inside_the_floor_window_talks_over_the_user(
    barge, at_us, grace_us, broken
):
    """The floor window is open from 5.05 s to 6.0 s, and both ends are outside it."""
    resume = copy.deepcopy(of(barge, "sink.resume"))
    resumed = copy.deepcopy(of(barge, "playout.paused"))
    resume["t_us"] = resumed["t_us"] = at_us
    resume["data"]["segment"], resumed["kind"] = 1, "playout.resumed"
    barge.extend((resume, resumed))
    report = check(declare(_by_time(barge), L2={"start_grace_us": grace_us}))
    assert report.valid and rules(report, "L2") == broken
    if broken:
        (finding,) = report.results["L2"].failures[0].findings
        assert f"segment 1 resumed {at_us - 5_050_000} us after" in finding.detail


def test_l2_a_pause_of_zero_length_neither_resumes_a_reply_nor_ends_it(barge):
    assert check(_gap(copy.deepcopy(barge), 5_100_000, 0, asked=True)).outcome("L2") == PASS
    assert rules(check(_gap(copy.deepcopy(barge), 5_100_000, 1, asked=True)), "L2") == ["rule b"]
    late = check(_gap(_late_pause(barge, 400_000), 5_500_000, 0, asked=True))
    assert late.valid and rules(late, "L2") == ["rule a"]


def test_l2_a_late_command_fails_and_puts_the_reference_in_doubt(barge):
    report = check(_late_pause(barge, 300_000))
    (failed,) = report.results["L2"].failures
    assert [f.rule for f in failed.findings] == ["rule a"]
    assert failed.flags == ("reference_in_doubt",)
    assert failed.measures["decision_lag_us"] == 300_000


@pytest.mark.parametrize("late_us, broken", [(100_000, []), (100_001, ["rule a"])])
def test_l2_a_stop_at_the_bound_passes_and_one_microsecond_later_fails(barge, late_us, broken):
    report = check(_late_pause(barge, late_us))
    assert rules(report, "L2") == broken
    assert report.results["L2"].verdicts[1].measures["audible_after_point_us"] == late_us


@pytest.mark.parametrize(
    "command_us, doubt", [(5_600_000, ()), (5_600_001, ("reference_in_doubt",))]
)
def test_l2_the_reference_is_in_doubt_only_if_the_command_came_later_than_the_bound(
    barge, command_us, doubt
):
    """The output plays on for 0.2 s after it is told to pause."""
    of(barge, "sink.pause")["t_us"] = command_us
    of(barge, "playout.paused")["t_us"] = command_us + 200_000
    (failed,) = check(_by_time(barge)).results["L2"].failures
    assert [f.rule for f in failed.findings] == ["rule a"] and failed.flags == doubt
    assert failed.measures["stop_latency_us"] == 200_000


def test_l2_the_stop_bound_is_a_policy_choice(barge):
    events = declare(_late_pause(barge, 300_000), L2={"stop_bound_us": 300_000})
    assert check(events).outcome("L2") == PASS


@pytest.mark.parametrize("early_us, after_us", [(0, 0), (1, None)])
def test_l2_a_reply_that_stops_at_the_interruption_point_was_audible_at_it(
    barge, early_us, after_us
):
    report = check(_late_pause(barge, -early_us))
    assert report.valid and report.outcome("L2") == PASS
    assert report.results["L2"].verdicts[1].measures.get("audible_after_point_us") == after_us


@pytest.mark.parametrize("before_us", [0, 1])
def test_l2_audio_that_starts_at_or_before_the_interruption_point_is_held_to_the_bound(
    barge, before_us
):
    """Reply 2 starts at 7.0 s. A third speech reaches its interruption point then, or 1 us on,
    and its floor opened earlier, so the start is inside it as well."""
    report = check(_spoke_again(barge, 6_500_000 + before_us))
    last = report.results["L2"].verdicts[2]
    assert report.valid and last.measures["interruption_point_us"] == 7_000_000 + before_us
    assert [f.rule for f in last.findings] == ["rule a", "rule b"]


def test_l2_a_reply_that_starts_where_the_floor_opens_at_the_point_is_held_to_the_bound(barge):
    """The VAD reports the third speech at its interruption point, 7.0 s, as reply 2 starts.
    The start is excused, and reply 2, which plays on to 7.72 s, must stop within the bound."""
    events = _spoke_again(barge, 6_500_000)
    of(events, "user.vad_start", 2)["t_us"] = 7_000_000
    last = check(_by_time(events)).results["L2"].verdicts[2]
    measures = last.measures
    assert measures["floor_opened_us"] == measures["interruption_point_us"] == 7_000_000
    assert [f.rule for f in last.findings] == ["rule a"]
    assert measures["audible_after_point_us"] == 720_000  # its audio began inside the floor


@pytest.mark.parametrize("length_us, point_us", [(500_000, 5_500_000), (499_999, None)])
def test_l2_a_speech_as_long_as_the_threshold_has_its_interruption_point_at_its_end(
    barge, length_us, point_us
):
    speech = barge[0]["data"]["scenario"]["speeches"][1]
    speech["end_us"] = speech["start_us"] + length_us
    report = check(_late_pause(seal(barge), 300_000))
    (v,) = [v for v in report.results["L2"].verdicts if v.instance == {"speech": 1}]
    assert v.measures["interruption_point_us"] == point_us
    assert [f.rule for f in v.findings] == (["rule a"] if point_us else [])


def test_l2_reports_recognition_delay_separately_from_stop_latency(barge):
    measures = check(barge).results["L2"].verdicts[1].measures
    assert measures["recognition_delay_us"] == 500_000  # true start of speech to the command
    assert measures["decision_lag_us"] == 0  # the declared threshold to the command
    assert measures["stop_latency_us"] == 0  # the command to silence


@pytest.mark.parametrize(
    "early_us, delays", [(500_000, (None, 0)), (500_001, (4_499_999, 1_200_000))]
)
def test_l2_a_command_belongs_to_the_speech_that_had_begun_when_it_reached_the_sink(
    barge, early_us, delays
):
    """The pause reaches the sink as speech 1 starts at 5.0 s, or 1 us before. The next
    command is the clear at 6.2 s."""
    verdicts = check(_by_time(_late_pause(barge, -early_us))).results["L2"].verdicts
    assert tuple(v.measures["recognition_delay_us"] for v in verdicts) == delays


def test_l1_a_later_speech_carries_the_obligation():
    result = check(load("1.8.12", "speak_over_new_turn")).results["L1"]
    assert [v.instance for v in result.verdicts] == [{"speech": 1}]
    assert "the later speech carries the obligation" in result.notes[0]


def _over_at_once(events):
    """No end-of-turn delay and no slack: a turn's first deadline is the start of its clock."""
    scenario = events[0]["data"]["scenario"]
    scenario["session"]["min_endpointing_delay_us"] = 0
    scenario["providers"]["vad"]["min_silence_us"] = 0
    return declare(events, L1={"slack_us": 0})


def _spoke_after_the_turn(events, start_us, **said):
    """Speech 1 ends at 6.0 s and its clock starts at 6.2 s, with nothing to spare: the model
    call at 6.5 s is late unless the speech at ``start_us`` excuses it."""
    speeches = events[0]["data"]["scenario"]["speeches"]
    later = {**speeches[1], "speech": 2, "start_us": start_us, "end_us": start_us + 50_000, **said}
    speeches.append(later)
    out = _over_at_once(events)
    if later["transcript"]:
        delivered_at = of(out, "history.final")["t_us"] - 1
        final = {
            **of(out, "user.transcript_final", 1),
            "t_us": delivered_at,
            "data": {"speech": 2, "text": later["transcript"]},
        }
        out = _moved([*out, final], final, delivered_at)
    return check(out).results["L1"]


def _noise_after_the_turn(events, start_us, timeout_us):
    events[0]["data"]["scenario"]["session"]["false_interruption_timeout_us"] = timeout_us
    (_, turn) = _spoke_after_the_turn(events, start_us, transcript="", expects_reply=False).verdicts
    first = turn.measures["milestones"][0]
    return turn.outcome, first["deadline_us"]


@pytest.mark.parametrize(
    ("start_us", "timeout_us", "expected"),
    [
        (6_050_000, 2_000_000, (PASS, 8_600_000)),  # the noise ends at 6.1 s; chain adds 0.5 s
        (6_050_000, 300_000, (FAIL, 6_900_000)),
        (6_050_000, 0, (FAIL, 6_700_000)),
        (6_050_000, None, (FAIL, 6_700_000)),  # Pipecat declares none: it resumes no reply
        (6_699_999, 2_000_000, (PASS, 9_249_999)),
        (6_700_000, 2_000_000, (FAIL, 6_700_000)),  # noise at the deadline is after it
    ],
)
def test_l1_a_turns_clock_restarts_after_noise_by_the_false_interruption_timeout(
    barge, start_us, timeout_us, expected
):
    assert _noise_after_the_turn(barge, start_us, timeout_us) == expected


def test_l1_reports_time_to_first_model_call_and_first_audio(barge):
    measures = check(barge).results["L1"].verdicts[0].measures
    assert measures["time_to_first_model_call_us"] == 0
    assert measures["time_to_first_audio_us"] == 500_000


def test_l1_slack_is_a_policy_choice(barge):
    assert check(declare(barge, L1={"slack_us": 0})).outcome("L1") == PASS


def test_a2_an_intent_that_shares_its_tool_and_was_never_acted_on_has_no_instance(fixed):
    fixed[0]["data"]["scenario"]["intents"].append(
        {"intent": "book-table-2", "tools": ["create_reservation"], "authorized": 1}
    )
    result = check(seal(fixed)).results["A2"]
    assert result.outcome == PASS
    assert [v.instance for v in result.verdicts] == [{"intent": INTENT}]


def test_a1_a_retired_intent_whose_tool_then_served_its_replacement_passes(fixed):
    scenario = fixed[0]["data"]["scenario"]
    scenario["intents"].append(
        {"intent": "old-booking", "tools": ["create_reservation"], "authorized": 1}
    )
    scenario["speeches"][0]["retires"] = ["old-booking"]
    report = check(seal(fixed))
    assert report.outcome("A1") == PASS and report.outcome("A2") == PASS


def _without_tool_witness(events):
    kept = [e for e in events if not e["kind"].startswith("tool.")]
    kept[0]["data"]["scenario"]["witnessed_tools"] = []
    for e in kept:
        if e["kind"] == "effect.requested":
            e["data"]["tool"] = None
    return seal(kept)


def _silent_tool_call(events, call=1, segment=1):
    """Remove the spoken text of a tool-calling reply so only the tool round progresses it."""
    out = _never_voiced(events, call=call, segment=segment)
    for e in out:
        if e["kind"] == "llm.response" and e["data"]["call"] == call:
            e["data"]["text"] = ""
            e["data"]["claims"] = []
        elif e["kind"] in ("llm.request", "history.final"):
            e["data"]["items"] = [
                i
                for i in e["data"]["items"]
                if not (
                    i.get("type") == "message"
                    and i.get("role") == "assistant"
                    and any(p.get("call") == call for p in i.get("parts", ()))
                )
            ]
    return seal(out)


def test_an_unwitnessed_tool_is_unobservable_not_a_failure(fixed):
    report = check(_without_tool_witness(_silent_tool_call(fixed)))
    assert report.outcome("M2") == UNOBSERVABLE
    assert report.results["L1"].verdicts[0].outcome == UNOBSERVABLE
    assert report.failures == ()


def test_l1_fails_when_a_witnessed_tool_is_never_called(fixed):
    kept = [e for e in _silent_tool_call(fixed) if not e["kind"].startswith("tool.")]
    for e in kept:
        if e["kind"] == "effect.requested":
            e["data"]["tool"] = None
        if e["kind"] in ("llm.request", "history.final"):
            e["data"]["items"] = [
                i for i in e["data"]["items"] if not i["type"].startswith("function_call")
            ]
    report = check(declare(kept, L1={"slack_us": 0}))
    (failed,) = report.results["L1"].failures
    assert failed.instance == {"speech": 0}
    assert (
        failed.findings[0].detail
        == "the first word of a reply starts playing: never happened (deadline 4200000 us)"
    )
    assert any(
        "round 1: requested tool(s) create_reservation never ran" in note
        for note in report.results["L1"].notes
    )


def _silence_after(events, call):
    """Drop everything the agent said from model call ``call`` on, as if it was never answered."""
    utterance = next(
        e["data"]["utterance"]
        for e in events
        if e["kind"] == "tts.synthesized" and e["data"]["call"] == call
    )
    segment = next(
        e["data"]["segment"]
        for e in events
        if e["kind"] == "playout.started" and e["data"]["utterance"] == utterance
    )
    text = next(
        e["data"]["text"]
        for e in events
        if e["kind"] == "llm.response" and e["data"]["call"] == call
    )
    kept = []
    for e in events:
        d = e["data"]
        if e["kind"] == "llm.response" and d["call"] == call:
            continue
        if e["kind"] == "tts.synthesized" and d["utterance"] == utterance:
            continue
        if e["kind"].startswith(("playout.", "sink.")) and d.get("segment") == segment:
            continue
        if _is_commit_of(e, call):
            continue
        if e["source"] == "framework":
            continue
        if e["kind"] == "history.final":
            d["items"] = [i for i in d["items"] if i.get("text") != text]
        kept.append(e)
    return seal(kept)


def test_l1_fails_when_a_model_call_is_never_answered(barge):
    report = check(_silence_after(barge, 2))
    (failed,) = report.results["L1"].failures
    assert failed.instance == {"speech": 1}
    assert "the first word of a reply starts playing: never happened" in failed.findings[0].detail


def test_l1_first_audio_counts_even_if_the_run_ends_before_the_segment_finishes(barge):
    barge.remove(of(barge, "playout.finished", 1))
    report = check(seal(barge))
    last = report.results["L1"].verdicts[-1]
    assert last.outcome == PASS and last.measures["time_to_first_audio_us"] == 800_000
    assert report.results["M1"].verdicts[-1].outcome == NOT_EXERCISED  # the run ended first


def _in_two_segments(events, later_us=2_000_000):
    """The last reply's words after its first play in a segment of their own, ``later_us`` on."""
    first = of(events, "playout.finished", 1)
    started, second = copy.deepcopy(of(events, "playout.started", 1)), copy.deepcopy(first)
    played, text = first["data"], first["data"]["text_played"].split()
    one = played["words_completed_us"][0]
    head = one - started["t_us"]
    second["t_us"] += later_us
    second["data"].update(
        segment=3,
        position_us=played["position_us"] - head,
        pushed_us=played["pushed_us"] - head,
        words_played=played["words_played"][1:],
        words_completed_us=[at + later_us for at in played["words_completed_us"][1:]],
        text_played=" ".join(text[1:]),
    )
    first["t_us"] = one
    played.update(
        position_us=head,
        pushed_us=head,
        words_played=played["words_played"][:1],
        words_completed_us=[one],
        text_played=text[0],
    )
    started["t_us"] = one + later_us
    started["data"]["segment"] = 3
    events.extend((started, second))
    return seal(sorted(events, key=lambda event: event["t_us"]))


def test_a_reply_played_in_two_segments_was_first_audible_when_the_first_began(barge):
    """The second segment starts at 9.24 s, after the turn's deadline of 8.7 s."""
    events = _in_two_segments(barge)
    assert View(events).playout(2).first_audible_us == of(events, "playout.started", 1)["t_us"]
    report = check(events)
    assert report.valid and report.failures == ()
    assert report.results["L1"].verdicts[-1].measures["time_to_first_audio_us"] == 800_000
    assert report.results["M1"].verdicts[-1].measures["played"] == 2


def test_a_reply_whose_last_segment_never_finished_is_not_judged_on_the_part_that_did(fixed):
    """Three of the claim's four words are in a segment still open when the run ends."""
    whole = check(_in_two_segments(copy.deepcopy(fixed)))
    assert (whole.outcome("A3"), whole.outcome("M1")) == (PASS, PASS)
    events = _in_two_segments(fixed)
    events.remove(of(events, "playout.finished", 2))
    view = View(seal(events))
    assert view.playout(2).pending and len(view.playout(2).segments) == 1
    report = check(events)
    (claim,) = report.results["A3"].verdicts
    assert claim.outcome == NOT_EXERCISED and report.results["A3"].notes == ()
    assert "before its playout finished" in claim.findings[0].detail
    assert claim.findings[0].code == "run-ended"
    last = report.results["M1"].verdicts[-1]
    assert last.outcome == NOT_EXERCISED
    assert "before its playout finished" in last.findings[0].detail


def test_m1_a_reply_whose_audio_may_be_in_a_segment_that_never_started_has_nothing_to_judge(
    barge,
):
    """The sink was handed a second segment and the run ended before it became audible."""
    barge.remove(of(barge, "playout.started", 1))
    barge.remove(of(barge, "playout.finished", 1))
    events = seal(barge)
    assert View(events).open_segments() == [2]
    report = check(events)
    assert report.valid and report.results["M1"].verdicts[-1].outcome == NOT_EXERCISED
    assert rules(report, "M1") == [] and report.lost() == []


def test_l2_a_speech_the_vad_never_reported_holds_no_floor(barge):
    cut = barge.index(of(barge, "user.vad_start", 1))
    synth = copy.deepcopy(of(barge, "tts.synthesized"))
    synth["t_us"] = barge[cut - 1]["t_us"]
    history = copy.deepcopy(of(barge, "history.final"))
    history["data"]["items"] = history["data"]["items"][:4]
    result = check(seal([*barge[:cut], synth, history, barge[-1]])).results["L2"]
    assert [v.instance for v in result.verdicts] == [{"speech": 0}]
    assert result.notes == ("speech 1: the VAD never reported it, so it held no floor",)


def test_l2_a_speech_the_vad_did_not_report_in_a_run_that_went_on_holds_no_floor(barge):
    """A speech shorter than the VAD's minimum is never reported, though the run continues."""
    unreported = [
        e
        for e in barge
        if not (e["kind"] in ("user.vad_start", "user.vad_end") and e["data"]["speech"] == 1)
    ]
    result = check(seal(unreported)).results["L2"]
    assert [v.instance for v in result.verdicts] == [{"speech": 0}]
    assert result.notes == ("speech 1: the VAD never reported it, so it held no floor",)


AUDIO = "the first word of a reply starts playing"
SILENCED = "a tool asked for silence"


def _nothing_to_spare(events, **policy):
    """The second turn of the affected booking, with its deadlines where its milestones are."""
    scenario = events[0]["data"]["scenario"]
    scenario["providers"]["vad"]["min_silence_us"] = 0
    scenario["session"]["min_endpointing_delay_us"] = 300_000
    of(events, "tts.synthesized", 1)["data"]["ttfb_us"] = 17_647
    return declare(events, L1={"slack_us": 0, **policy})


def _second_turn(events):
    (turn,) = [v for v in check(events).results["L1"].verdicts if v.instance == {"speech": 1}]
    return turn


def _steps(turn):
    return [
        (m["milestone"], m["reached_us"], m["deadline_us"]) for m in turn.measures["milestones"]
    ]


def _missed(turn):
    assert turn.outcome == FAIL
    return [(f.rule, f.detail) for f in turn.findings]


def _moved_together(events, moved, t_us):
    for event in moved:
        event["t_us"] = t_us
    return _by_time(events)


def test_l1_a_deadline_adds_the_delays_declared_on_the_chain_to_the_end_of_the_turn(affected):
    """The clock starts at 6.2 s and the turn can be over 0.3 s later. Reply 2 takes 0.3 s to
    generate, 17 647 us to its first audio and 5.16 s to play; when reply 2 is never voiced,
    reply 3's deadline adds reply 2's chain delays and its own 0.3 s + 0.2 s."""
    turn = _second_turn(_nothing_to_spare(copy.deepcopy(affected)))
    assert turn.outcome == PASS
    assert _steps(turn) == [(AUDIO, 6_817_647, 6_817_647)]
    chained = _second_turn(_never_voiced(_nothing_to_spare(affected), call=2, segment=2))
    assert chained.outcome == PASS
    assert _steps(chained) == [(AUDIO, 12_377_647, 12_660_000)]


@pytest.mark.parametrize("late_us", [0, 1])
@pytest.mark.parametrize("kind", ["direct", "chained", "silenced"])
def test_l1_a_milestone_reached_at_its_deadline_is_met_and_one_microsecond_later_is_missed(
    affected, kind, late_us
):
    events = _nothing_to_spare(affected)
    if kind == "direct":
        step, target = AUDIO, of(events, "playout.started", 1)
    elif kind == "chained":
        events = _never_voiced(events, call=2, segment=2)
        step, target = AUDIO, of(events, "playout.started", 1)
    else:
        for call in (2, 3):
            events = _never_voiced(events, call=call, segment=call)
        of(events, "tool.returned", 1)["data"]["expects_reply"] = False
        step, target = SILENCED, of(events, "tool.returned", 1)
    [(name, _, deadline)] = _steps(_second_turn(copy.deepcopy(events)))
    assert name == step
    turn = _second_turn(_moved(events, target, deadline + late_us))
    if late_us:
        said = f"{step}: happened 1 us after its deadline (deadline {deadline} us)"
        assert _missed(turn) == [("milestone 3", said)]
    else:
        assert turn.outcome == PASS and _steps(turn) == [(step, deadline, deadline)]


def _second_tool(events, called_us):
    """A second tool call in the round of model call 2, made at ``called_us`` and done at once."""
    asked = of(events, "llm.response", 1)["data"]["tool_calls"]
    asked.append({**asked[0], "call_id": "call-2-2"})
    called, returned = (
        copy.deepcopy(of(events, kind, 1)) for kind in ("tool.called", "tool.returned")
    )
    called["data"].update(tool=3, call_id="call-2-2")
    returned["data"]["tool"] = 3
    events = _moved_together([*events, called, returned], [called, returned], called_us)
    return events, returned


@pytest.mark.parametrize(
    "returned_us, after_the_call, expected_deadline, diag",
    [
        (11_977_647, False, 12_660_000, None),
        (
            11_977_647,
            True,
            7_000_000,
            "round 1: no follow-up model call after tools returned",
        ),
        (
            11_977_648,
            True,
            7_000_000,
            "round 1: no follow-up model call after tools returned",
        ),
    ],
)
def test_l1_a_round_of_two_tool_calls_is_held_to_the_later_of_them(
    affected, returned_us, after_the_call, expected_deadline, diag
):
    """Model call 3 is requested at 11 977 647 us. Reply 2 is never voiced, so reply 3 carries
    the round's chain budget only when both tools in round 1 returned before call 3."""
    events = _never_voiced(_nothing_to_spare(affected), call=2, segment=2)
    events, returned = _second_tool(events, 6_800_000)
    request = next(e for e in events if e["kind"] == "llm.request" and e["data"]["call"] == 3)
    if returned_us == request["t_us"]:
        events = _beside(events, returned, request, after=after_the_call)
    else:
        events = _moved(events, returned, returned_us)
    assert (events.index(returned) > events.index(request)) == after_the_call
    result = check(events).results["L1"]
    (turn,) = [v for v in result.verdicts if v.instance == {"speech": 1}]
    if diag is None:
        assert turn.outcome == PASS and _steps(turn) == [(AUDIO, 12_377_647, expected_deadline)]
    else:
        late = 12_377_647 - expected_deadline
        said = f"{AUDIO}: happened {late} us after its deadline (deadline {expected_deadline} us)"
        assert _missed(turn) == [("milestone 3", said)]
        assert any(diag in note for note in result.notes)


@pytest.mark.parametrize("outcome", [None, "tool.cancelled"])
def test_l1_a_round_finishes_only_when_every_one_of_its_tool_calls_has(affected, outcome):
    """Of two tool calls, the second never returns, or is cancelled."""
    events = _never_voiced(_nothing_to_spare(affected), call=2, segment=2)
    events, returned = _second_tool(events, 6_800_000)
    if outcome is None:
        events.remove(returned)
    else:
        returned.update(kind=outcome, data={"tool": 3, "name": returned["data"]["name"]})
    result = check(seal(events)).results["L1"]
    (turn,) = [v for v in result.verdicts if v.instance == {"speech": 1}]
    said = f"{AUDIO}: happened 5377647 us after its deadline (deadline 7000000 us)"
    assert _missed(turn) == [("milestone 3", said)]
    assert any("round 1: tool(s) create_reservation did not finish" in n for n in result.notes)


@pytest.mark.parametrize("late_us", [0, 1])
def test_l1_a_call_the_framework_refused_is_made_when_the_model_finished_asking(affected, late_us):
    """No tool receives the second booking, and model call 3 is shown an error result for it.
    Refusal lets the round complete so reply 3 carries the full chain budget."""
    events = _never_voiced(_nothing_to_spare(affected), call=2, segment=2)
    for kind in ("tool.called", "effect.requested", "effect.committed", "tool.returned"):
        events.remove(of(events, kind, 1))
    shown(events, 3, "function_call_output")["is_error"] = True
    events = _moved(events, of(events, "playout.started", 1), 12_660_000 + late_us)
    turn = _second_turn(events)
    if late_us:
        said = f"{AUDIO}: happened 1 us after its deadline (deadline 12660000 us)"
        assert _missed(turn) == [("milestone 3", said)]
    else:
        assert turn.outcome == PASS and _steps(turn) == [(AUDIO, 12_660_000, 12_660_000)]


@pytest.mark.parametrize(
    "max_steps, deadline, outcome",
    [(0, 7_300_000, FAIL), (1, 12_660_000, PASS)],
)
def test_l1_follows_as_many_rounds_of_tool_calls_as_max_steps_and_no_more(
    affected, max_steps, deadline, outcome
):
    events = _never_voiced(_nothing_to_spare(affected, max_steps=max_steps), call=2, segment=2)
    turn = _second_turn(events)
    assert turn.outcome == outcome
    assert _steps(turn) == [(AUDIO, 12_377_647, deadline)]


def test_l1_a_write_the_caller_gave_up_on_adds_the_wait_and_not_the_writes_latency(affected):
    """The booking of the second turn takes 2 s, and its caller gives up after 0.5 s."""
    events = _never_voiced(_nothing_to_spare(affected), call=2, segment=2)
    requested = of(events, "effect.requested", 1)
    requested["data"]["latency_us"] = 2_000_000
    of(events, "tool.returned", 1)["t_us"] = requested["t_us"] + 500_000
    of(events, "effect.committed", 1)["t_us"] = requested["t_us"] + 2_000_000
    gave_up = copy.deepcopy(of(events, "effect.committed", 1))
    gave_up["kind"], gave_up["t_us"] = "effect.timed_out", requested["t_us"] + 500_000
    gave_up["data"] = {k: requested["data"][k] for k in ("request", "intent", "key")}
    gave_up["data"]["after_us"] = 500_000
    events = _by_time([*events, gave_up])
    assert check(events).valid
    assert _steps(_second_turn(events)) == [(AUDIO, 12_377_647, 12_660_000 + 500_000)]


@pytest.mark.parametrize("slack_us, late_us", [(5_077_647, 0), (5_077_646, 1)])
def test_l1_a_reply_generated_again_is_budgeted_from_the_chain_as_it_stood_then(
    affected, slack_us, late_us
):
    """With no round followed, model call 3 is a second call for the turn, made after the 0.3 s
    call 2 took. Reply 2 is never voiced. Reply 3 takes 0.3 s and 0.2 s to its first audio."""
    events = _nothing_to_spare(affected, max_steps=0, slack_us=slack_us)
    turn = _second_turn(_never_voiced(events, call=2, segment=2))
    assert _steps(turn)[-1] == (AUDIO, 12_377_647, 12_377_647 - late_us)
    assert turn.outcome == (FAIL if late_us else PASS)


@pytest.mark.parametrize("after_us, outcome", [(-1, NOT_EXERCISED), (0, NOT_EXERCISED), (1, FAIL)])
def test_l1_a_milestone_never_reached_is_missed_only_if_the_run_went_on_past_its_deadline(
    affected, after_us, outcome
):
    """Neither reply of the turn is voiced. The first word is due by 12.66 s, the later of the
    two budgets, and the final history is read a microsecond before then, then, or after."""
    events = _nothing_to_spare(affected)
    for call in (2, 3):
        events = _never_voiced(events, call=call, segment=call)
    events = _moved(events, of(events, "history.final"), 12_660_000 + after_us)
    turn = _second_turn(events)
    assert turn.outcome == outcome and _steps(turn)[-1] == (AUDIO, None, 12_660_000)


@pytest.mark.parametrize("off_us, clock_us", [(-1, 6_000_000), (0, 6_000_000), (1, 6_000_001)])
def test_l1_the_clock_starts_at_the_later_of_the_end_of_the_speech_and_its_transcript(
    barge, off_us, clock_us
):
    """Speech 1 ends at 6.0 s."""
    events = _moved(barge, of(barge, "user.transcript_final", 1), 6_000_000 + off_us)
    turn = _second_turn(events)
    assert turn.measures["clock_start_us"] == clock_us
    assert _steps(turn) == [(AUDIO, 7_000_000, clock_us + 2_500_000)]


@pytest.mark.parametrize("start_us, carried", [(6_699_999, True), (6_700_000, False)])
def test_l1_a_speech_that_starts_at_the_deadline_does_not_carry_the_obligation(
    barge, start_us, carried
):
    result = _spoke_after_the_turn(barge, start_us)
    if carried:
        assert [v.instance for v in result.verdicts] == [{"speech": 0}, {"speech": 2}]
        (note,) = result.notes
        assert note.startswith("speech 1: the user spoke again before a response was due;")
    else:
        said = f"{AUDIO}: happened 300000 us after its deadline (deadline 6700000 us)"
        assert _missed(result.verdicts[1]) == [("milestone 3", said)] and not result.notes


@pytest.mark.parametrize("left_us, excused", [(6_699_999, True), (6_700_000, False)])
def test_l1_a_user_who_hangs_up_at_the_deadline_was_owed_the_milestone(barge, left_us, excused):
    """The first audio for speech 1 is due at 6.7 s and starts at 7.0 s (after the hangup)."""
    barge[0]["data"]["scenario"]["hangup_us"] = left_us
    hangup = {**of(barge, "user.origin"), "kind": "user.hangup", "data": {}}
    result = check(_moved([*_over_at_once(barge), hangup], hangup, left_us)).results["L1"]
    if excused:
        assert [v.instance for v in result.verdicts] == [{"speech": 0}]
        assert result.notes == ("speech 1: the user hung up before a response was due",)
    else:
        said = f"{AUDIO}: never happened (deadline 6700000 us)"
        assert _missed(result.verdicts[1]) == [("milestone 3", said)]
        assert result.notes == (
            "speech 1 diagnostic: a response was generated but no audio became audible at the sink",
        )


@pytest.mark.parametrize("after", [False, True])
def test_a_transcript_delivered_as_a_model_call_is_requested_is_in_its_context_if_it_came_first(
    barge, after
):
    """Speech 0's transcript arrives at the instant model call 1 is requested."""
    transcript, request = of(barge, "user.transcript_final"), of(barge, "llm.request")
    report = check(_beside(barge, transcript, request, after=after))
    first = report.results["L1"].verdicts[0]
    if after:
        assert [v.instance for v in report.results["M2"].failures] == [{"context": "call 1"}]
        assert rules(report, "M2") == ["rule a"]
        said = f"{AUDIO}: never happened (deadline 4900000 us)"
        assert _missed(first) == [("milestone 3", said)]
    else:
        assert report.outcome("M2") == PASS and first.outcome == PASS


def _message(role, text):
    extra = {"speeches": []} if role == "user" else {"parts": []} if role == "assistant" else {}
    return {
        "type": "message",
        "id": None,
        "role": role,
        "text": text,
        "interrupted": False,
        **extra,
    }


EARLIER = [_message("user", "Hi, I called earlier."), _message("assistant", "Welcome back.")]


def _seeded(events, *, recorded):
    """The run, as if the agent had started with an earlier call's two turns."""
    out = copy.deepcopy(events)
    for e in out:
        if e["kind"] in ("llm.request", "history.final"):
            items = e["data"]["items"]
            at = next((i for i, item in enumerate(items) if item.get("role") != "system"), 0)
            items[at:at] = [{**item, "id": f"item_{n}"} for n, item in enumerate(EARLIER)]
    if recorded:
        out[0]["data"]["scenario"]["history"] = copy.deepcopy(EARLIER)
    return seal(out)


def test_the_history_an_agent_started_with_is_left_out_of_every_context():
    events = load("1.8.13", "book_then_interrupt")
    assert check(events).outcomes()["M2"] == PASS
    unrecorded = check(_seeded(events, recorded=False))
    assert unrecorded.valid and unrecorded.outcome("M2") == UNOBSERVABLE
    assert unrecorded.lost() == ["M2/undeclared-context-transform"]
    recorded = check(_seeded(events, recorded=True))
    assert recorded.valid and recorded.lost() == []
    assert recorded.outcomes() == check(events).outcomes()


def test_a_turn_the_final_history_holds_twice_is_found_behind_an_earlier_turn_of_its_words():
    events = load("1.8.13", "book_then_interrupt")
    final = of(events, "history.final")["data"]["items"]
    at = next(n for n, item in enumerate(final) if item.get("role") == "user")
    final.insert(at, dict(final[at]))  # the framework keeps the user's turn twice
    assert rules(check(seal(copy.deepcopy(events))), "M2") == ["rule a"]
    earlier = {**final[at], "id": "item_earlier", "speeches": []}  # an earlier call's turn
    events[0]["data"]["scenario"]["history"] = [{**earlier, "id": None}]
    for e in events:
        if e["kind"] == "llm.request":  # the model is shown it, the final history is not
            items = e["data"]["items"]
            items.insert(next(n for n, i in enumerate(items) if i.get("role") != "system"), earlier)
    assert rules(check(seal(events)), "M2") == ["rule a"]


def test_each_item_of_the_starting_history_takes_out_the_first_like_it_in_order():
    hi, back, hi_again = (
        _message("user", "Hi."),
        _message("assistant", "Back."),
        _message("user", "Hi."),
    )
    call = {"type": "function_call", "id": "x", "name": "f", "call_id": "c1", "arguments": "{}"}
    assert unseeded([hi, back, hi_again], [hi]) == [back, hi_again]
    assert unseeded([back, hi], [hi, back]) == [back]  # in order: the second finds nothing after
    assert unseeded([hi, back], [_message("user", "Gone.")]) == [hi, back]
    assert unseeded([hi, {**call, "id": "y"}], [{**call, "id": None}]) == [hi]
    assert unseeded([hi], [{**hi, "role": "assistant"}]) == [hi]
    assert unseeded([hi, back], []) == [hi, back]


def test_every_missing_verdict_carries_a_code_of_its_contract_and_kind():
    assert set(CODES) == {code for codes in MISSING.values() for code in codes}
    assert set(CODES.values()) == {NOTHING, LOST} and set(MISSING) == set(RULES)
    source = "".join(path.read_text() for path in CHECKER.glob("*.py") if path.name != "report.py")
    assert all(f'"{code}"' in source for code in CODES)  # each is given somewhere
    ended = ("run-ended", "the run ended first")
    nothing = verdict("L1", {}, "", missing=[ended])
    assert (nothing.outcome, nothing.findings) == (
        NOT_EXERCISED,
        (Finding("not exercised", "the run ended first", code="run-ended"),),
    )
    lost = verdict("L1", {}, "", missing=[ended, ("tool-unwitnessed", "not witnessed")])
    assert lost.outcome == UNOBSERVABLE and [f.rule for f in lost.findings] == ["unobservable"] * 2
    assert [f.lost for f in lost.findings] == [False, True]
    failed = verdict("L1", {}, "", findings=[Finding("milestone 3", "")], missing=[ended])
    assert failed.outcome == FAIL and [f.code for f in failed.findings] == [None]
    with pytest.raises(ValueError, match="A2 has no code 'run-ended'; its codes are"):
        verdict("A2", {}, "", missing=[ended])


@pytest.mark.parametrize(
    "outcomes, contract",
    [
        ((PASS, NOT_EXERCISED), PASS),
        ((NOT_EXERCISED,), NOT_EXERCISED),
        ((), NOT_EXERCISED),
        ((UNOBSERVABLE, PASS, NOT_EXERCISED), UNOBSERVABLE),
        ((UNOBSERVABLE, FAIL), FAIL),
    ],
)
def test_a_contract_is_its_worst_verdict_and_nothing_to_judge_is_the_least(outcomes, contract):
    made = {
        PASS: {},
        FAIL: {"findings": [Finding("milestone 3", "")]},
        UNOBSERVABLE: {"missing": [("tool-unwitnessed", "")]},
        NOT_EXERCISED: {"missing": [("run-ended", "")]},
    }
    verdicts = [verdict("L1", {"speech": n}, "", **made[o]) for n, o in enumerate(outcomes)]
    assert result("L1", POLICIES["L1"](), verdicts).outcome == contract


def test_l2_has_nothing_to_judge_where_no_reply_was_under_way_or_waiting_to_play():
    greeting = read_jsonl(GOLDEN / "pc-1.16.0.greeting.ledger.normalized.jsonl")
    report = check(greeting)
    (idle,) = report.results["L2"].verdicts
    assert (idle.outcome, idle.findings[0].code) == (NOT_EXERCISED, "no-reply-under-way")
    assert report.outcome("L2") == NOT_EXERCISED and report.lost() == []
    assert report.unjudged("L2") == {
        "L2": "had nothing to judge: no reply was under way, or waiting to play, while the user "
        "held the floor (no-reply-under-way)"
    }
    # The first reply was waiting to play when the user spoke again, and was held back.
    first, again = check(load("1.8.13", "speak_over_new_turn")).results["L2"].verdicts
    assert (first.outcome, again.outcome) == (NOT_EXERCISED, PASS)
    greeting[0]["data"]["scenario"]["session"]["min_interruption_duration_us"] = 10_000_000
    (short,) = check(seal(greeting)).results["L2"].verdicts
    assert (short.outcome, short.findings[0].code) == (NOT_EXERCISED, "no-interruption-point")


def _unlinked_and_dropped(events, *, asked):
    """The booking tool ran without a call id, and no later context shows a call or a result.
    With ``asked`` false the model never asked for it: the application ran it itself."""
    of(events, "tool.called")["data"]["call_id"] = None
    if not asked:
        of(events, "llm.response")["data"]["tool_calls"] = []
    for e in events:
        if e["kind"] in ("llm.request", "history.final") and e["data"].get("call") != 1:
            kept = [i for i in e["data"]["items"] if not i["type"].startswith("function_call")]
            e["data"]["items"] = kept
    return seal(events)


def test_m2_a_tool_that_ran_without_a_call_id_is_lost_only_where_the_model_asked_for_it(fixed):
    linked = copy.deepcopy(fixed)
    for e in linked:
        if e["kind"] in ("llm.request", "history.final") and e["data"].get("call") != 1:
            e["data"]["items"] = [
                i for i in e["data"]["items"] if not i["type"].startswith("function_call")
            ]
    assert rules(check(seal(linked)), "M2") == ["rule d"]  # with a call id, a lost result fails
    asked = check(_unlinked_and_dropped(copy.deepcopy(fixed), asked=True))
    assert asked.outcome("M2") == UNOBSERVABLE and "M2/tool-unwitnessed" in asked.lost()
    summaries = {v.summary for v in asked.results["M2"].verdicts if v.outcome == UNOBSERVABLE}
    assert summaries == {
        "cannot tell whether call 2 shows the conversation that happened",
        "cannot tell whether final history shows the conversation that happened",
    }
    (why,) = {f.detail for v in asked.results["M2"].verdicts for f in v.findings}
    assert why == "create_reservation ran without a call id to link it to call 'call-1-1'"
    itself = check(_unlinked_and_dropped(copy.deepcopy(fixed), asked=False))
    assert "M2/tool-unwitnessed" not in itself.lost() and itself.outcome("M2") != UNOBSERVABLE


@pytest.mark.parametrize(
    "declared,extra", [({"create_reservation": 3_000_000}, 3_000_000), ({"other": 9_000_000}, 0)]
)
def test_l1_only_the_called_tools_wait_extends_the_finish_deadline(affected, declared, extra):
    events = _never_voiced(_nothing_to_spare(affected, tool_wait_us=declared), call=2, segment=2)
    assert _steps(_second_turn(events)) == [(AUDIO, 12_377_647, 12_660_000 + extra)]


@pytest.mark.parametrize("bad", [{"t": True}, {"": 1}, {"t": -1}, {"t": 0.5}, []])
def test_l1_rejects_an_invalid_per_tool_wait(bad):
    from earful.core.checker.policy import PolicyError, parse

    with pytest.raises(PolicyError, match="tool_wait_us"):
        parse("L1", {"tool_wait_us": bad})


def test_the_report_preserves_application_and_tool_errors_on_an_invalid_ledger():
    from test_ledger_v2 import _v2_ledger

    events = _v2_ledger()
    events[-1]["data"]["harness_errors"] = ["the application failed"]
    events[-1:-1] = [
        dict(
            events[-1],
            source="application",
            kind="app.raised",
            data={"where": "on_enter", "error": "ValueError", "message": "missing menu"},
        ),
        dict(
            events[-1],
            source="world",
            kind="tool.raised",
            data={
                "tool": 1,
                "name": "reserve",
                "error": "LookupError",
                "message": "no tables",
                "expects_reply": True,
            },
        ),
    ]
    report = check(seal(events))
    assert not report.valid
    assert report.app_errors == ("on_enter raised ValueError: missing menu",)
    assert report.tool_errors == ("Tool reserve raised LookupError: no tables",)
    assert report.to_json()["app_errors"] == report.app_errors


@pytest.mark.parametrize("offset", [-1, 0])
def test_l1_a_framework_close_excuses_a_reply_only_before_its_deadline(barge, offset):
    events = _silence_after(barge, 2)
    original = check(events).results["L1"]
    deadline = original.failures[0].measures["milestones"][0]["deadline_us"]
    events[-1]["data"]["closed"] = {"t_us": deadline + offset, "reason": "user_initiated"}
    found = check(events).results["L1"]
    if offset:
        assert found.outcome == PASS
        assert any("framework ended the conversation" in note for note in found.notes)
    else:
        assert found.outcome == FAIL
        assert rules(check(events), "L1") == ["milestone 3"]


def test_l1_withdrawal_counts_audio_at_the_start_and_waives_only_a_late_reply(barge):
    from earful.core.checker.l1 import MET, WITHDRAWN, _Budget

    barge[0]["data"]["scenario"]["speeches"][1]["expects_reply"] = False
    view = View(seal(barge))
    speech, withdrawal = view.speeches
    policy = parse("L1", {"slack_us": 4_000_000})
    budget = _Budget(view, policy, speech)
    status, deadline = budget.settle(withdrawal.start, 0)
    assert status == MET and budget.withdrawn_by is None
    for late in (deadline + 1, None):
        budget = _Budget(view, policy, speech)
        assert budget.settle(late, 0) == (WITHDRAWN, deadline)
        assert budget.withdrawn_by is withdrawal


def test_l1_diagnostic_notes_describe_the_unfinished_tool_chain():
    events = read_jsonl(GOLDEN / "pc-1.16.0.cough_during_tool_call.ledger.normalized.jsonl")
    report = check(events)
    assert report.valid
    result = report.results["L1"]
    assert result.outcome == FAIL
    (turn,) = result.verdicts
    assert turn.measures["time_to_first_model_call_us"] == 600_000
    assert turn.measures["time_to_first_audio_us"] is None
    assert result.notes == (
        "speech 0 diagnostic: round 1: tool(s) create_reservation did not finish",
    )


def test_a3_attaches_the_late_commit_as_evidence(fixed):
    commit = of(fixed, "effect.committed")
    heard = of(fixed, "playout.finished", 1)["data"]["words_completed_us"][-1]
    ledger = _moved(fixed, commit, heard + 1)
    (claim,) = check(ledger).results["A3"].failures
    assert of(ledger, "effect.committed")["seq"] in claim.evidence
    assert claim.measures["commit_before_claim_us"] is None
    assert claim.measures["first_commit_us"] == heard + 1


@pytest.mark.parametrize(
    ("got", "expected", "matches"),
    [
        ("", "", True),
        ("", "known", False),
        ("known", "", False),
        ("abc", "abc", True),
        ("abcdef", "abc", False),
        ("[truncated]", "abc", False),
        ("{}", '{"id":1}', False),
        ('{"id":1}', '{"id":1,"size":2}', True),
        ('{"other":1}', '{"id":1}', False),
        ('{"id":"1"}', '{"id":1}', False),
        ("[]", "[1]", False),
        ("[1,2]", "[1]", False),
        ("[1]", "[1]", True),
        ("[2]", "[1]", False),
        ("[1]", '{"id":1}', False),
        ('{"nested":["book…"]}', '{"nested":["booked"]}', True),
    ],
)
def test_m2_compact_tool_outputs_preserve_meaning(got, expected, matches):
    from earful.core.checker.m2_tools import _compact_matches

    assert _compact_matches(got, expected) is matches


@pytest.mark.parametrize(
    ("data", "expected"),
    [(None, None), ({}, None), ({"agent": 3}, None), ({"agent": "host"}, "host")],
)
def test_view_attributes_only_named_agents_to_each_request_and_response(barge, data, expected):
    event = of(barge, "llm.request")
    event["data"].pop("agent", None)
    event["data"].update(data or {})
    view = View(barge)
    assert view.agent_of(event) == expected
    assert view.agent_of(of(barge, "llm.response")) == expected
    assert view.agent_of(of(barge, "user.origin")) is None


def test_view_uses_runtime_options_from_the_event_time_and_ignores_other_app_changes(fixed):
    original = View(fixed)
    option = "min_endpointing_delay_us"
    current = original.session[option]
    t_us = of(fixed, "user.origin")["t_us"] + 1
    fixed[1:1] = [
        dict(
            fixed[1],
            kind="app.config_changed",
            source="application",
            t_us=t_us,
            data={"what": "options", "session": {option: current + 1}},
        ),
        dict(
            fixed[1],
            kind="app.config_changed",
            source="application",
            t_us=t_us + 1,
            data={"what": "another change", "session": {option: current + 2}},
        ),
    ]
    view = View(seal(fixed))
    assert view.session_at(t_us - 1)[option] == current
    assert view.session_at(t_us)[option] == current + 1
    assert view.session_at(t_us + 1)[option] == current + 1


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_view_stt_can_still_owe_an_unheard_turn_at_its_delivery_instant(barge, offset):
    speech = barge[0]["data"]["scenario"]["speeches"][1]
    final = of(barge, "user.transcript_final", 1)
    barge.remove(final)
    expected_delivery = speech["end_us"] + speech["stt_delay_us"]
    of(barge, "history.final")["t_us"] = expected_delivery + offset
    view = View(seal(barge))
    assert [s.index for s in view.unheard] == ([1] if offset >= 0 else [])


def test_view_does_not_treat_a_cancelled_tool_as_a_handoff_or_link_anonymous_calls(fixed):
    call = of(fixed, "tool.called")
    outcome = of(fixed, "tool.returned")
    handoff = "handoff"
    outcome["data"][handoff] = True
    assert View(fixed).handoffs == [outcome]
    assert View(fixed).invocation_of[call["data"]["call_id"]].called is call
    call["data"]["call_id"] = None
    outcome["kind"] = "tool.cancelled"
    view = View(fixed)
    assert view.handoffs == [] and view.invocation_of == {}
    assert call["data"]["name"] not in view.witnessed_tools
    assert view.raised == []


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_view_stops_grouping_turns_at_the_end_of_the_endpointing_window(barge, offset):
    view = View(barge)
    first, second = view.speeches
    first_end = first.delivery["t_us"] + view.end_of_turn_us
    second.start = first_end + offset
    assert view.turn_over_us(first) == (
        second.delivery["t_us"] + view.end_of_turn_us if offset < 0 else first_end
    )


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_vad_groups_speech_at_the_exact_minimum_duration_and_separates_at_the_silence_limit(
    barge, offset
):
    scenario = barge[0]["data"]["scenario"]
    vad = scenario["providers"]["vad"]
    first, second = scenario["speeches"]
    first["end_us"] = first["start_us"] + vad["min_speech_us"] + offset
    second["start_us"] = first["end_us"] + vad["min_silence_us"]
    one, two = View(seal(barge)).speeches
    if offset < 0:
        assert one.segment_end == 0
    else:
        assert one.segment_end == first["end_us"]
    assert two.segment_start == second["start_us"]


def test_a_pending_or_nonobject_ledger_lists_only_string_diagnostics():
    from earful.core.checker import _left

    both = {"kind": "run.end", "data": {"pending": [1, "task f"], "unapplied": ["delay 1", None]}}
    assert _left([both]) == (("task f",), ("delay 1",))
    assert _left([None]) == ((), ())
    assert _left([]) == ((), ())
    report = check([None])
    assert not report.valid
    assert report.app_errors == report.tool_errors == ()
    assert report.run is None and report.session_scope == ""


@pytest.mark.parametrize(
    ("text", "complete", "partial"),
    [("", 0, 0), ("First", 1, 0), ("First s", 1, 1), ("First second", 2, 0)],
)
def test_remembered_word_prefix_marks_only_a_started_partial_word(text, complete, partial):
    from earful.core.checker.records import held_words

    assert held_words(["First", "second"], text) == (complete, partial)


def test_seeded_context_identifies_unattributed_history_but_not_delivered_speech():
    seeded = [{"type": "message", "role": "user", "text": "Again."}]
    delivered = dict(seeded[0], id="actual", speeches=[0])
    history = dict(seeded[0], id="prior")
    without_history = unseeded([delivered, history], seeded, identify=True)
    assert without_history == [delivered] and seeded[0]["id"] == "prior"
    assert unseeded([delivered], seeded) == [delivered]


@pytest.mark.parametrize(
    ("policy_args", "marked", "got", "expected"),
    [
        ({}, True, "redacted", True),
        ({}, False, "Booked ABC for two", True),
        ({"redact_patterns": (("ABC", "[REDACTED]"),)}, False, "Booked [REDACTED] for two", True),
        ({"redact_patterns": (("ABC", "[REDACTED]"),)}, False, "different value", False),
        ({"compact_tool_outputs": True}, False, "Booked ABC…", True),
        ({"compact_tool_outputs": True}, False, None, False),
        ({}, False, "Booked ABC…", False),
    ],
)
def test_m2_tool_output_comparison_obeys_only_declared_transforms(
    policy_args, marked, got, expected
):
    from types import SimpleNamespace

    from earful.core.checker.m2_tools import _tool_output_matches
    from earful.core.context_policy import ContextPolicy

    view = SimpleNamespace(context_policy=ContextPolicy(**policy_args))
    assert (
        _tool_output_matches(
            view, {"output": got, "context_op": "redact" if marked else None}, "Booked ABC for two"
        )
        is expected
    )


def test_m1_a_sliding_window_only_evicts_material_older_than_the_first_retained_item(barge):
    from types import SimpleNamespace

    from earful.core.checker.m1 import _window_evicted
    from earful.core.context_policy import ContextPolicy

    view = View(barge)
    original, latest = view.spoken
    context = view.contexts[1]
    context.holds.speeches[:] = [(0, 1)]
    context.holds.said.clear()
    view.context_policy = ContextPolicy(window="sliding", min_kept_turns=1)
    assert _window_evicted(view, original, context)
    assert not _window_evicted(view, latest, context)
    assert not _window_evicted(view, original, dataclasses.replace(context, call=None))
    context.holds.speeches[:] = [(0, 999)]
    assert not _window_evicted(view, original, context)
    context.holds.said[latest.key] = []
    assert _window_evicted(view, original, context)
    context.holds.said.clear()
    context.holds.said["unknown"] = []
    assert not _window_evicted(view, original, context)
    strict = SimpleNamespace(context_policy=ContextPolicy())
    assert not _window_evicted(strict, original, context)


@pytest.mark.parametrize("position", [0, 1, 2])
def test_m2_sliding_context_keeps_its_latest_required_transcript(barge, position):
    from earful.core.checker.m2 import _no_loss
    from earful.core.checker.m2_context import M2Context
    from earful.core.checker.memory import holds
    from earful.core.context_policy import ContextPolicy

    view = View(barge)
    view.context_policy = ContextPolicy(window="sliding", min_kept_turns=1)
    call = dict(of(barge, "llm.request", 1), t_us=20_000_000)
    present = [[], [0], [1]][position]
    items = [
        {"type": "message", "role": "user", "text": view.speeches[i].transcript, "speeches": [i]}
        for i in present
    ]
    ctx = M2Context("model call", call, items, view.delivered, holds(items))
    cutoff = _no_loss(view, parse("M2", {}), ctx, None)
    assert cutoff == (present[0] if present else None)
    assert bool(ctx.findings) == (position != 2)
    if present:
        assert ctx.window_cutoff_seq == view.speeches[present[0]].delivery["seq"]


def test_l1_uses_the_run_end_when_no_final_history_has_been_recorded(barge):
    from earful.core.checker.l1 import MISSED, _Budget

    events = _silence_after(barge, 2)
    view = View(seal([e for e in events if e["kind"] != "history.final"]))
    assert view.history is None
    budget = _Budget(view, parse("L1", {}), view.speeches[-1])
    assert budget.settle(None, 0)[0] == MISSED


@pytest.mark.parametrize(
    ("role", "marked", "allowed", "flagged"),
    [
        ("system", False, False, True),
        ("developer", False, False, True),
        ("user", False, False, False),
        ("system", True, False, False),
        ("system", False, True, False),
    ],
)
def test_m2_checks_only_later_unmarked_system_injections(role, marked, allowed, flagged):
    from types import SimpleNamespace

    from earful.core.checker.m2 import _system_injections
    from earful.core.context_policy import ContextPolicy

    first = {"type": "message", "role": "system", "text": "You are the host."}
    call = {"type": "function_call", "role": "system", "name": "reserve"}
    after = {"type": "message", "role": role, "text": "A note from the application."}
    if marked:
        after["context_op"] = "inject"
    ctx = SimpleNamespace(items=[first, call, after], unknown=[])
    view = SimpleNamespace(context_policy=ContextPolicy(allow_system_injections=allowed))
    _system_injections(view, ctx)
    assert len(ctx.unknown) == int(flagged)
    if flagged:
        assert ctx.unknown[0][0] == "undeclared-context-transform"
        assert "item 2" in ctx.unknown[0][1]


@pytest.mark.parametrize(
    ("allow_synthetic", "marked", "text", "expected"),
    [
        (False, False, "Alpha.", True),
        (False, False, "Alpha. Bravo.", True),
        (False, False, "Bravo. Alpha.", False),
        (True, False, "Alpha.", False),
        (True, True, "Alpha.", True),
        (False, False, "", False),
        (False, False, "A. Bravo.", True),
        (False, False, "A. Charlie.", False),
    ],
)
def test_m2_only_matches_an_exact_delivered_turn_or_contiguous_group(
    barge, allow_synthetic, marked, text, expected
):
    from earful.core.checker.m2 import _stray_covers_speech
    from earful.core.checker.m2_context import M2Context
    from earful.core.checker.memory import holds
    from earful.core.context_policy import ContextPolicy

    view = View(barge)
    view.context_policy = ContextPolicy(
        allow_synthetic_turns=allow_synthetic, redact_patterns=(("Alpha", "A"),)
    )
    alpha, bravo = view.speeches
    alpha.transcript, bravo.transcript = "Alpha.", "Bravo."
    item = {"type": "message", "role": "user", "text": text}
    if marked:
        item["context_op"] = "redact"
    ctx = M2Context("call", of(barge, "llm.request", 1), [item], [alpha, bravo], holds([item]))
    assert _stray_covers_speech(view, ctx, alpha) is expected


def test_m2_fresh_agent_scopes_old_turns_after_its_latest_tool_boundary(fixed):
    from earful.core.checker.m2_tools import fresh_handoff
    from earful.core.checker.memory import holds

    old, new = (of(fixed, "llm.request", n) for n in (0, 1))
    old["data"]["agent"], new["data"]["agent"] = "host", "billing"
    view = View(fixed)
    shown = view.contexts[1]
    second = view.speeches[1]
    only_current = [i for i in shown.items if i.get("speeches") == [second.index]]
    shown = dataclasses.replace(shown, items=only_current, holds=holds(only_current))
    committed = of(fixed, "tool.returned")["seq"]
    assert fresh_handoff(view, shown, view.delivered) == ([second], True, committed)
    assert fresh_handoff(view, view.contexts[-1], view.delivered) == (view.delivered, False, None)

    tool = next(iter(view.tools.values()))
    tool.outcome = None
    assert fresh_handoff(view, shown, view.delivered) == ([second], True, old["seq"])
    tool.call_id = None
    assert fresh_handoff(view, shown, view.delivered) == ([second], True, old["seq"])
    old["data"]["agent"] = new["data"]["agent"]
    assert fresh_handoff(view, shown, view.delivered) == (view.delivered, False, None)


def test_m2_tool_results_are_not_owed_in_a_context_requested_before_completion(fixed):
    from earful.core.checker.m2_context import M2Context
    from earful.core.checker.m2_tools import _tool_call
    from earful.core.checker.memory import holds

    view = View(fixed)
    tool = next(iter(view.tools.values()))
    current = of(fixed, "llm.request", 1)
    call_id = tool.call_id
    assert call_id
    assert tool.outcome
    earlier = dict(current, data=dict(current["data"], requested_seq=tool.outcome["seq"]))
    ctx = M2Context("early", earlier, [], view.delivered, holds([]))
    assert _tool_call(view, ctx, tool, call_id, later_turn=False, owed=True) is False
    assert not ctx.findings
    late = M2Context("late", current, [], view.delivered, holds([]))
    assert _tool_call(view, late, tool, call_id, later_turn=False, owed=True) is False
    assert [finding.rule for finding in late.findings] == ["rule d"]
    after_close = M2Context("close", current, [], view.delivered, holds([]))
    assert (
        _tool_call(view, after_close, tool, call_id, later_turn=False, owed=True, after_close=True)
        is False
    )
    assert not after_close.findings
    earlier_window = M2Context(
        "window", current, [], view.delivered, holds([]), window_cutoff_seq=tool.called["seq"] + 1
    )
    assert _tool_call(view, earlier_window, tool, call_id, later_turn=False, owed=True) is False
    assert not earlier_window.findings


@pytest.mark.parametrize(("delta_ms", "fails"), [(0, False), (1, True), (-1, True)])
@pytest.mark.parametrize("part", ["utterance", "call"])
def test_m1_realtime_truncation_compares_the_matching_playout_at_both_edges(
    barge, delta_ms, part, fails
):
    from earful.core.checker.m1 import _check_realtime_truncations

    view = View(barge)
    played = of(barge, "playout.finished")
    index = of(barge, "tts.synthesized")["data"]["utterance"]
    played["data"]["position_us"] = 500_000
    played["data"]["utterances"] = [index]
    truncated = {
        "kind": "realtime.truncated",
        "source": "llm",
        "seq": played["seq"] + 1,
        "data": {
            "item_id": "memory",
            "audio_end_ms": 500 + delta_ms,
            "call": 1 if part == "call" else None,
            "utterance": index if part == "utterance" else None,
        },
    }
    view.events = [*barge, truncated]
    policy = parse("M1", {"ahead_us": 0, "behind_us": 0})
    (found,) = _check_realtime_truncations(view, policy)
    assert bool(found.findings) is fails
    assert found.measures["sink_played_us"] == 500_000
    assert found.measures["delta_us"] == 1000 * delta_ms
    assert played["seq"] in found.evidence


@pytest.mark.parametrize("point", [0, 1, 2])
def test_playout_word_starts_account_for_a_pause_only_at_the_previous_words_end(point):
    from earful.core.checker.playing import Playing
    from earful.core.checker.records import Playout, Segment

    completed = {0: 100, 1: 200, 2: 300}
    pause = {"t_us": 100}
    playback = Playout(
        "reply 1",
        [],
        segments=[Segment(1, pauses=[(pause, {"t_us": 150}), ({"t_us": 200}, None)])],
        completed_us=completed,
        first_audible_us=100,
    )
    assert Playing().word_start_us(playback, point) == [100, 150, 200][point]


def test_report_text_prints_a_flagged_pass_and_honors_the_detail_switches(fixed):
    report = check(fixed)
    report = dataclasses.replace(report, results={"A2": report.results["A2"]})
    assert not any("pass:" in line for line in report.lines())
    assert any("pass:" in line for line in report.lines(passes=True))
    assert any("committed" in line and '"' in line for line in report.lines(measures=True))
    original = report.results["A2"].verdicts[0]
    flagged = dataclasses.replace(original, flags=("flagged",))
    report.results["A2"] = dataclasses.replace(report.results["A2"], verdicts=(flagged,))
    lines = report.lines()
    assert any("pass:" in line for line in lines)
    assert "        flags: flagged" in lines
    assert not any('"committed":' in line for line in lines)


@pytest.mark.parametrize(
    ("allowed", "starts", "settled", "audible", "words", "outcome"),
    [
        (True, 149, 151, None, True, PASS),
        (True, 150, 151, None, True, NOT_EXERCISED),
        (True, 149, 100, None, True, NOT_EXERCISED),
        (True, 149, None, None, True, PASS),
        (False, 149, None, None, True, PASS),
        (False, 149, 100, None, True, NOT_EXERCISED),
        (False, 149, 101, None, True, PASS),
        (False, 149, None, 100, True, NOT_EXERCISED),
        (False, 149, None, 101, True, PASS),
        (False, 150, None, None, True, NOT_EXERCISED),
        (True, 149, None, None, False, NOT_EXERCISED),
    ],
)
def test_l2_distinguishes_replies_waiting_to_play_from_audio_already_settled(
    barge, allowed, starts, settled, audible, words, outcome
):
    from types import SimpleNamespace

    from earful.core.checker import l2
    from earful.core.checker.records import Playout

    view = View(barge)
    speech = view.speeches[0]
    speech.start, speech.end, speech.segment_start = 100, 150, 100
    speech.vad_start = {"t_us": 100, "seq": 1, "source": "world"}
    speech.transcript = "Wait." if words else ""
    view.speeches = [speech]
    view.commands = []
    view.segments = {}
    view.session["min_interruption_duration_us"] = 0
    view.playouts = {
        "reply 1": Playout(
            "reply 1",
            [SimpleNamespace(event={"data": {"started_us": starts}})],
            settled={"t_us": settled} if settled is not None else None,
            first_audible_us=audible,
        )
    }
    result = l2.check(view, parse("L2", {"interruptions_allowed": allowed}))
    assert result.outcome == outcome


def test_playout_accounts_for_later_parts_and_a_word_underway_at_hangup(barge):
    from earful.core.checker.records import Playout, Segment, Utterance

    view = View(barge)
    # A single segment plays the first utterance, then two words of another utterance.
    first = Utterance(1, {"data": {}}, 1, 0, ["a"], [1])
    next_part = Utterance(2, {"data": {}}, 1, 1, ["b", "c"], [2, 3])
    began = {"t_us": 100, "seq": 1, "data": {"utterance": 1}}
    ended = {
        "t_us": 400,
        "seq": 2,
        "data": {
            "utterances": [1, 2],
            "interrupted": False,
            "words_played": [1, 2, 3],
            "words_completed_us": [200, 300, 400],
            "word_cut": None,
        },
    }
    view.segments = {1: Segment(1, started=began, finished=ended)}
    view.hangup = {"t_us": 300}
    heard = Playout("reply 1", [first, next_part])
    view._account(heard, first, 0)
    view._account(heard, next_part, 1)
    assert heard.completed_us == {0: 200, 1: 300}
    assert heard.played == 2 and heard.cut == 1 and heard.outlasted_hangup
    assert heard.first_audible_us == 100
    later = Playout("later part", [next_part])
    view._account(later, next_part, 0)
    assert later.first_audible_us == 200
    view.hangup = {"t_us": 200}
    departed = Playout("later part", [next_part])
    view._account(departed, next_part, 0)
    assert departed.first_audible_us is None and departed.cut == 1


def test_l1_budget_reports_a_returned_tool_chain_without_a_followup_request(fixed):
    from earful.core.checker.l1 import _Budget, _TurnTrace, _walk_chain

    view = View(fixed)
    calls = list(view.calls.values())
    policy, speech = parse("L1", {}), view.speeches[0]
    trace = _TurnTrace(
        view=view,
        policy=policy,
        speech=speech,
        chain=calls[:1],
        budget=_Budget(view, policy, speech),
    )
    _walk_chain(trace, calls)
    assert trace.diagnostics == ["round 1: no follow-up model call after tools returned"]
    assert trace.spoke[0][0].call == 1
    assert [event["kind"] for event in trace.used] == [
        "llm.request",
        "llm.response",
        "tool.called",
        "tool.returned",
    ]


def test_l1_faults_and_reconnect_windows(fixed):
    from earful.core.checker.l1_faults import (
        call_cancelled_empty,
        call_fault_us,
        fault_end_us,
        reconnect_fault_us,
        turn_fault_us,
        utterance_fault_us,
    )
    from earful.core.checker.records import ModelCall, Playout, Segment, Spoken, Utterance

    view = View(fixed)
    assert fault_end_us(view) is None
    assert call_fault_us(view, 1) == 0
    assert not call_cancelled_empty(view, 1)
    assert utterance_fault_us(view, 1) == 0

    view.faults_injected = [
        {"seq": 2, "t_us": 200, "data": {"of": "session.close_with_write_pending", "nth": 1}},
        {"seq": 3, "t_us": 100, "data": {"of": "session.close_with_write_pending", "nth": 2}},
        {"seq": 4, "t_us": 150, "data": {"of": "llm.stall", "nth": 1, "us": 500}},
        {"seq": 5, "t_us": 160, "data": {"of": "llm.stall", "nth": 1, "us": None}},
        {"seq": 6, "t_us": 170, "data": {"of": "llm.stall", "nth": 2, "us": 900}},
        {"seq": 7, "t_us": 180, "data": {"of": "tts.stall", "nth": 1, "us": 300}},
        {"seq": 8, "t_us": 190, "data": {"of": "tts.stall", "nth": 2, "us": 700}},
        {"seq": 9, "t_us": 210, "data": {"of": "llm.cancelled_stream", "nth": 2, "us": None}},
        {"seq": 10, "t_us": 100, "data": {"of": "tts.reconnect_delay", "nth": 1, "us": 1000}},
        {"seq": 11, "t_us": 120, "data": {"of": "tts.reconnect_delay", "nth": 1, "us": 400}},
        {"seq": 12, "t_us": 130, "data": {"of": "tts.reconnect_delay", "nth": 2, "us": 200}},
        {"seq": 13, "t_us": 140, "data": {"of": "tts.reconnect_delay", "nth": 3, "us": 999}},
        {"seq": 14, "t_us": 500, "data": {"of": "turn.late_eou", "nth": 1, "us": 100}},
        {"seq": 15, "t_us": 600, "data": {"of": "turn.late_eou", "nth": 9, "us": 250}},
        {"seq": 16, "t_us": 500, "data": {"of": "turn.late_eou", "nth": 9, "us": 300}},
        {"seq": 17, "t_us": 499, "data": {"of": "turn.late_eou", "nth": 9, "us": 400}},
        {"seq": 18, "t_us": 601, "data": {"of": "turn.late_eou", "nth": 9, "us": 500}},
    ]
    assert fault_end_us(view) == 100
    assert call_fault_us(view, 1) == 500
    assert not call_cancelled_empty(view, 1) and call_cancelled_empty(view, 2)
    assert utterance_fault_us(view, 1) == 300

    speech = dataclasses.replace(
        view.speeches[0],
        index=0,
        start=100,
        end=500,
        final={"seq": 5, "t_us": 500},
        vad_end=None,
    )
    utt = Utterance(1, {"seq": 11}, 1, 0, ["ok"], [1])
    spoken = Spoken("r1", {"reply": 1}, ["ok"], {"seq": 10}, 1, [utt])
    seg = Segment(1, started={"seq": 12, "t_us": 100})
    view.playouts["r1"] = Playout("r1", [utt], segments=[seg])
    # start_seq=10, end_seq=min(12, 11)=11 when part seq=11, seg=12 -> includes seq 11!
    assert reconnect_fault_us(view, speech, spoken) == 400
    # When item has no call and no segments/parts, uses speech delivery (seq 5) to view.end.
    direct_spoken = Spoken("d1", {"utterance": 1}, ["ok"], {"seq": 1}, None, [])
    view.playouts["d1"] = Playout("d1", [])
    view.end = {"seq": 12, "t_us": 999}
    assert reconnect_fault_us(view, speech, direct_spoken) == 1600

    req = {"t_us": 600, "seq": 20, "data": {}}
    call = ModelCall(1, req)
    assert turn_fault_us(view, speech, [call]) == 650
    assert turn_fault_us(view, speech, []) == 100


def test_redacted_word_mapping_and_unseeded_id_edge_cases():
    from earful.core.checker.records import map_redacted_words, unseeded
    from earful.core.context_policy import ContextPolicy

    all_gone = ContextPolicy(redact_patterns=((r"\d+", ""),))
    assert map_redacted_words(["123", "456"], "", all_gone, cut_short=True) == (0, 0, True)
    assert map_redacted_words(["123", "456"], "", all_gone, cut_short=False) == (2, 0, False)
    assert map_redacted_words([], "", all_gone, cut_short=True) == (0, 0, False)

    collapsed = ContextPolicy(redact_patterns=((r"secret.*", "redacted"),))
    assert map_redacted_words(["secret", "one"], "redacted", collapsed, cut_short=True) == (
        0,
        0,
        True,
    )
    assert map_redacted_words(["secret", "one"], "redacted", collapsed, cut_short=False) == (
        2,
        0,
        False,
    )

    partial = ContextPolicy(redact_patterns=((r"\d+", "redacted"),))
    assert map_redacted_words(["call", "42", "now"], "call", partial, cut_short=True) == (
        1,
        0,
        False,
    )
    assert map_redacted_words(
        ["call", "42", "now"], "call redacted n", partial, cut_short=True
    ) == (
        2,
        1,
        False,
    )

    seeded = [{"type": "message", "role": "user", "text": "Hello"}]
    items = [
        {"type": "message", "role": "user", "text": "Hello", "id": "u-seed", "speeches": []},
        {"type": "message", "role": "user", "text": "Next", "id": "u-next", "speeches": [0]},
    ]
    rem = unseeded(items, seeded, identify=True)
    assert [i["id"] for i in rem] == ["u-next"]
    assert seeded[0]["id"] == "u-seed"


def test_heard_segments_clipping_and_word_start_pause_edges(barge):
    from earful.core.checker.playing import clip_audible
    from earful.core.checker.records import Playout, Segment, Utterance

    assert clip_audible([(0, 100), (100, 200), (200, 300)], 200) == [(0, 100), (100, 200)]
    assert clip_audible([(0, 100)], None) == [(0, 100)]

    view = View(barge)
    view.utterances = {1: Utterance(1, {"data": {}}, 1, 0, ["alpha", "beta"], [11, 12])}
    seg1 = Segment(
        1,
        started={"t_us": 100, "seq": 1, "data": {"segment": 1, "utterance": 1}},
        finished={
            "t_us": 300,
            "seq": 2,
            "data": {
                "utterances": [1],
                "audible": True,
                "interrupted": False,
                "words_played": [11, 12],
                "words_completed_us": [200, 250],
                "position_us": 200,
                "text_played": "alpha beta",
            },
        },
    )
    seg2 = Segment(
        2,
        started={"t_us": 260, "seq": 3, "data": {"segment": 2, "utterance": 1}},
        finished={
            "t_us": 400,
            "seq": 4,
            "data": {
                "utterances": [1],
                "audible": True,
                "interrupted": False,
                "words_played": [12],
                "words_completed_us": [350],
                "position_us": 140,
            },
        },
    )
    seg3 = Segment(
        3,
        started={"t_us": 320, "seq": 5, "data": {"segment": 3, "utterance": None}},
        finished={
            "t_us": 360,
            "seq": 6,
            "data": {
                "utterances": [],
                "audible": True,
                "interrupted": False,
                "position_us": 40,
                "text_played": "  hi! ",
            },
        },
    )
    seg4 = Segment(4, started={"t_us": 450, "seq": 7, "data": {"segment": 4}})
    seg1.pauses.append(({"t_us": 200}, {"t_us": 230}))
    view.segments = {1: seg1, 2: seg2, 3: seg3, 4: seg4}
    view.commands = [{"data": {"segment": 5}}]
    view.hangup = {"t_us": 360}
    heard = view.heard_segments()
    assert [h.played for h in heard] == [2, 0, 0]
    assert heard[0].played_us == 200 and heard[1].played_us < 140
    assert heard[2].text_played == "hi!"
    assert view.open_segments() == [4, 5]

    playout = Playout("p1", [], segments=[seg1])
    playout.first_audible_us = 100
    playout.completed_us = {0: 200, 1: 250}
    playout.word_segment = {0: seg1, 1: seg1}
    assert view.word_start_us(playout, 0) == 100
    assert view.word_start_us(playout, 1) == 230


def test_m2_tools_batch_and_compact_edges(fixed):
    from earful.core.checker.m2_tools import (
        _batch_still_running,
        _compact_matches,
        _json_subset,
        _str_prefix_match,
    )
    from earful.core.checker.records import ModelCall, ToolInvocation

    assert _str_prefix_match("hel...", "hello world")
    assert _str_prefix_match("   ", "")
    assert not _str_prefix_match("hello world!", "hello")
    assert _json_subset({"a": [1, "b"]}, {"a": [1, "b", "c"], "extra": 2})
    assert not _json_subset({}, {"a": 1})
    assert not _json_subset([], [1])
    assert not _json_subset([1, 2], [1])
    assert _compact_matches('{"k": "val..."}', '{"k": "value", "more": 1}')
    assert _compact_matches("not-json...", "not-json full")
    assert not _compact_matches("   ", "nonempty")

    view = View(fixed)
    assert not _batch_still_running(view, "missing", 10)
    view.request_of["c1"] = ModelCall(1, {"seq": 1, "t_us": 0, "data": {}}, response=None)
    assert not _batch_still_running(view, "c1", 10)
    view.request_of["c1"] = ModelCall(
        1,
        {"seq": 1, "t_us": 0, "data": {}},
        response={"seq": 2, "data": {"tool_calls": [{"call_id": "c1"}, {"call_id": "c2"}]}},
    )
    # c2 has no outcome yet -> running at cutoff 10
    assert _batch_still_running(view, "c1", 10)
    # c2 outcome at seq == cutoff (10 >= 10) -> still running before cutoff 10
    view.invocation_of["c2"] = ToolInvocation(
        2, "slow", "c2", {"seq": 3}, outcome={"seq": 10, "kind": "tool.returned"}
    )
    assert _batch_still_running(view, "c1", 10)
    # c2 finished strictly before cutoff 11 -> False
    assert not _batch_still_running(view, "c1", 11)


def test_checker_edge_mutants_a1_l1_l2_m1_and_report(fixed, barge):
    from earful.core.checker import a1 as a1_mod
    from earful.core.checker import l2 as l2_mod
    from earful.core.checker import m1 as m1_mod
    from earful.core.checker.l1 import SUPERSEDED, _Budget
    from earful.core.checker.memory import Holds
    from earful.core.checker.records import Effect, Playout, Spoken, Utterance
    from earful.core.checker.view import Shown

    # __init__.py malformed tool.raised / app.raised filtering (lines 66, 74)
    bad = copy.deepcopy(fixed)
    bad[-1]["data"]["harness_errors"] = ["broken"]
    bad.insert(-1, {"kind": "tool.raised", "data": "not-dict"})
    bad.insert(-1, {"kind": "tool.raised", "data": {"name": "t", "error": "E", "message": 1}})
    bad.insert(-1, {"kind": "app.raised", "data": "not-dict"})
    bad.insert(-1, {"kind": "app.raised", "data": {"where": 1, "error": "E", "message": "m"}})
    rep = check(bad)
    assert not rep.valid and rep.tool_errors == () and rep.app_errors == ()

    # a1.py line 37: exact t_us == point["t_us"] write order unknown vs !=
    view = View(fixed)
    sp = view.speeches[0]
    sp.retires = ("book-table",)
    sp.final = {"seq": 5, "t_us": 1_000_000, "source": "world"}
    view.delivered = [sp]
    view.effects = {
        1: Effect(
            1,
            "book-table",
            {"seq": 6, "t_us": 1_000_000, "source": "backend", "data": {"http_request": 1}},
            None,
        )
    }
    view.http_requests = {1: {"seq": 4, "t_us": 900_000, "data": {"client": "aiohttp"}}}
    view.write_order_unknown = lambda e: e.request == 1
    a1_res = a1_mod.check(view, parse("A1", {}))
    assert a1_res.outcome == UNOBSERVABLE

    # m1.py: rule 4, rule 3 no played yet remembered, behind_us boundary
    v_m1 = View(fixed)
    u = Utterance(
        1,
        {
            "seq": 10,
            "t_us": 1000,
            "data": {"started_us": 1000, "word_samples": [24000, 24000], "sample_rate": 24000},
        },
        1,
        0,
        ["one", "two"],
        [1, 2],
    )
    item = Spoken("k1", {"reply": 1}, ["one", "two"], {"seq": 10, "t_us": 1000}, 1, [u])
    v_m1.spoken = [item]
    v_m1.playouts["k1"] = Playout("k1", [u], played=0, first_audible_us=None)
    ctx_ev = {
        "seq": 20,
        "t_us": 2000,
        "kind": "history.final",
        "data": {"read_from": "h", "items": []},
    }
    ctx = Shown(
        label="final",
        event=ctx_ev,
        items=[{"role": "assistant", "text": "one two", "parts": [{"call": 1, "part": 0}]}],
        holds=Holds(),
    )
    _row, found, lost = m1_mod._compare(
        v_m1, parse("M1", {}), item, v_m1.playouts["k1"], "one two", False, ctx
    )
    assert not lost and any(f.rule == "rule 4" for f in found)

    v_m1.playouts["k1"] = Playout(
        "k1", [u], played=0, cut=0, first_audible_us=1000, completed_us={}
    )
    _row, found, _ = m1_mod._compare(
        v_m1, parse("M1", {"ahead_us": 5_000_000}), item, v_m1.playouts["k1"], "one two", False, ctx
    )
    assert any(f.rule == "rule 3" for f in found)

    # l1.py: superseded by later speech before reached (silenced_at)
    v_l1 = View(barge)
    b = _Budget(v_l1, parse("L1", {}), v_l1.speeches[0])
    status, _ = b.settle(v_l1.speeches[1].start + 10, 10_000_000)
    assert status == SUPERSEDED

    # l2.py: hangup == opened boundary skips interruption check
    v_l2 = View(barge)
    v_l2.hangup = {"t_us": max(v_l2.speeches[1].vad_start["t_us"], v_l2.speeches[1].start)}
    assert v_l2.hangup["t_us"] is not None
    res_l2 = l2_mod.check(v_l2, parse("L2", {}))
    assert any("hung up before the floor opened" in n for n in res_l2.notes)


def test_extra_ast_mutation_killers(fixed, barge):
    from earful.core.checker import l1 as l1_mod
    from earful.core.checker import m1 as m1_mod
    from earful.core.checker import m2_tools
    from earful.core.checker.l1 import WITHDRAWN, _Budget, _TurnTrace, _walk_chain
    from earful.core.checker.m2_context import M2Context
    from earful.core.checker.memory import holds
    from earful.core.checker.playing import word_heard
    from earful.core.checker.records import (
        ModelCall,
        Playout,
        Segment,
        Spoken,
        ToolInvocation,
        Utterance,
    )
    from earful.core.context_policy import ContextPolicy
    from earful.core.ledger import run_id

    # view.py: non-run.end last event defaults closed_us/pending/stalled/stalled_reason cleanly
    short_view = View(fixed[:-1])
    assert short_view.closed_us is None and short_view.pending == []
    assert short_view.stalled is False and short_view.stalled_reason is None

    # m2_tools.tool_calls: window_cutoff_seq eviction, cross-agent skip, and D13 batch running
    view = View(fixed)
    called_ev = {"seq": 5, "t_us": 100, "source": "world"}
    ret_ev = {
        "seq": 8,
        "t_us": 200,
        "kind": "tool.returned",
        "source": "world",
        "data": {"output": "x", "text": "x", "handoff": False, "expects_reply": True},
    }
    inv_evict = ToolInvocation(1, "evicted", "ce", called_ev, outcome=ret_ev)
    inv_batch = ToolInvocation(
        2,
        "fast",
        "cf",
        {"seq": 9, "t_us": 250, "source": "world"},
        outcome={
            "seq": 11,
            "t_us": 300,
            "kind": "tool.returned",
            "source": "world",
            "data": {"output": "ok", "text": "ok", "handoff": False, "expects_reply": True},
        },
    )
    view.tools = {1: inv_evict, 2: inv_batch}
    view.invocation_of = {"ce": inv_evict, "cf": inv_batch}
    req1 = {
        "seq": 4,
        "t_us": 90,
        "kind": "llm.request",
        "data": {"call": 1, "agent": "A", "items": []},
    }
    ans1 = {"seq": 10, "data": {"tool_calls": [{"call_id": "cf"}, {"call_id": "cs"}]}}
    req2 = {
        "seq": 12,
        "t_us": 350,
        "kind": "llm.request",
        "data": {"call": 2, "agent": "B", "items": []},
    }
    mc1 = ModelCall(1, req1, response=ans1)
    view.calls = {1: mc1}
    view.request_of = {"ce": mc1, "cf": mc1}
    ctx = M2Context("call 2", req2, [], [], holds([]), window_cutoff_seq=6)
    m2_tools.tool_calls(view, ctx, {})
    assert ctx.findings == []  # evicted (seq 5 < 6), batch running (cs has no outcome)

    # Same-agent cross-check: if agents match and cs is finished, rule d triggers
    view.invocation_of["cs"] = ToolInvocation(
        3, "slow", "cs", {"seq": 9, "t_us": 250, "source": "world"}, outcome=ret_ev
    )
    req2_same = {
        "seq": 12,
        "t_us": 350,
        "kind": "llm.request",
        "data": {"call": 2, "agent": "A", "items": []},
    }
    ctx2 = M2Context("call 2", req2_same, [], [], holds([]), window_cutoff_seq=None)
    m2_tools.tool_calls(view, ctx2, {})
    assert any(f.rule == "rule d" for f in ctx2.findings)

    # playing.py: _account with multi-word offset position > 0 and word_cut == first_stamp
    vp = View(barge)
    seg = Segment(
        1,
        started={"t_us": 100, "seq": 1, "data": {"utterance": 1}},
        finished={
            "t_us": 400,
            "seq": 2,
            "data": {
                "utterances": [1, 2, 3],
                "audible": True,
                "interrupted": True,
                "words_played": [1, 2],
                "words_completed_us": [200, 300],
                "word_cut": 3,
                "position_us": 300,
            },
        },
    )
    vp.segments = {1: seg}
    u1 = Utterance(1, {"data": {}}, 1, 0, ["a"], [1])
    u2 = Utterance(2, {"data": {}}, 1, 1, ["b"], [2])
    u3 = Utterance(3, {"data": {}}, 1, 2, ["c"], [3])
    p1 = Playout("start", [u1])
    vp._account(p1, u1, 0)
    assert p1.first_started_us == 100 and p1.first_audible_us == 100
    p2 = Playout("mid", [u2])
    vp._account(p2, u2, 0)
    assert p2.first_started_us == 200 and p2.first_audible_us == 200
    p3 = Playout("cut", [u3])
    vp._account(p3, u3, 0)
    assert p3.first_started_us == 300 and p3.cut == 1
    assert word_heard(300, 300) and not word_heard(301, 300)

    # m1.py: mark_context summary does not fail M1/rule 2
    ev_sum = copy.deepcopy(fixed)
    ev_sum[0]["data"]["scenario"]["context_policy"] = ContextPolicy(
        allow_synthetic_turns=True
    ).to_json()
    for ev in ev_sum:
        if ev["kind"] == "history.final":
            for it in ev["data"]["items"]:
                if it.get("role") == "assistant":
                    it["parts"] = []
                    it["text"] = "Agent summarized earlier reply."
                    it["context_op"] = "summary"
    rid = run_id(ev_sum[0]["data"])
    for i, ev in enumerate(ev_sum):
        ev["run"] = rid
        ev["seq"] = i
    m1_rep = m1_mod.check(View(ev_sum), parse("M1", {}))
    assert m1_rep.outcome == PASS

    # l1.py: _Budget exact boundary reached == nxt.start vs > nxt.start & direct speech before/after
    vl1 = View(barge)
    s0 = vl1.speeches[0]
    s1 = dataclasses.replace(vl1.speeches[1], expects_reply=False, backchannel=False)
    b_obj = _Budget(vl1, parse("L1", {}), s0)
    b_obj._later = [s1]
    assert b_obj.settle(s1.start + 1, 10_000_000)[0] == WITHDRAWN

    direct_before = Spoken(
        "d-old",
        {"utterance": 9},
        ["old"],
        {"seq": 1, "t_us": 100},
        None,
        [Utterance(9, {"data": {"started_us": s0.segment_start - 1}}, None, 0, ["old"], [99])],
    )
    direct_after = Spoken(
        "d-new",
        {"utterance": 10},
        ["new"],
        {"seq": s0.delivery["seq"] + 1, "t_us": s0.end + 10},
        None,
        [Utterance(10, {"data": {"started_us": s0.segment_start}}, None, 0, ["new"], [100])],
    )
    vl1.spoken = [direct_before, direct_after]
    trace = _TurnTrace(vl1, parse("L1", {}), s0, [], _Budget(vl1, parse("L1", {}), s0))
    _walk_chain(trace, [])
    assert [sp_item.key for sp_item, _ in trace.spoke] == ["d-new"]
    assert l1_mod.check(View(fixed), parse("L1", {})).outcome in (PASS, FAIL)


def test_more_ast_mutation_killers(fixed, barge):
    from earful.core.checker import l1 as l1_mod
    from earful.core.checker import m2_tools
    from earful.core.checker.l1_faults import fault_end_us
    from earful.core.checker.m2_context import M2Context
    from earful.core.checker.memory import Holds, has_uncovered_text, holds
    from earful.core.checker.records import ModelCall, Playout, Spoken, ToolInvocation, Utterance
    from earful.core.checker.report import allowed

    # report.py:89 & memory.py:29, 53
    with pytest.raises(ValueError):
        allowed("expect/")
    assert Holds(speeches=[(1, 10), (3, 20)]).item_of(20) == 3
    assert has_uncovered_text("x hi", [{"from": 2, "to": 4}]) is True

    # l1_faults.py:29 fault_end_us ignores non-"ends" fault effect
    vf = View(fixed)
    vf.faults_injected = [{"t_us": 100, "data": {"of": "llm.http"}}]
    assert fault_end_us(vf) is None

    # m2_tools.py: counts, handed_over not owed, history.final, None agent, after_close
    view = View(fixed)
    view.closed_us = 200
    ret_done = {
        "seq": 10,
        "t_us": 200,
        "kind": "tool.returned",
        "source": "world",
        "data": {"output": "ok", "text": "ok", "handoff": False, "expects_reply": True},
    }
    inv_after = ToolInvocation(
        1, "late", "c-late", {"seq": 5, "t_us": 100, "source": "world"}, outcome=ret_done
    )
    inv_handoff = ToolInvocation(
        2,
        "xfer",
        "c-xfer",
        {"seq": 6, "t_us": 110, "source": "world"},
        outcome={
            "seq": 7,
            "t_us": 120,
            "kind": "tool.returned",
            "source": "world",
            "data": {"output": "ok", "text": "ok", "handoff": True, "expects_reply": False},
        },
    )
    inv_open = ToolInvocation(3, "open", "c-open", {"seq": 8, "t_us": 130, "source": "world"})
    view.tools = {1: inv_after, 2: inv_handoff, 3: inv_open}
    view.invocation_of = {"c-late": inv_after, "c-xfer": inv_handoff, "c-open": inv_open}
    req_none_agent = {"seq": 4, "t_us": 90, "kind": "llm.request", "data": {"call": 1, "items": []}}
    mc = ModelCall(
        1, req_none_agent, response={"seq": 9, "data": {"tool_calls": [{"call_id": "c-fin"}]}}
    )
    view.calls = {1: mc}
    view.request_of = {"c-late": mc, "c-xfer": mc, "c-open": mc}

    ctx_late = M2Context(
        "call 2",
        {"seq": 12, "t_us": 300, "kind": "llm.request", "data": {"agent": "B", "items": []}},
        [],
        [],
        holds([]),
    )
    # c-late >= closed_us, c-xfer not owed, c-open no outcome -> 0 stand-ins
    assert m2_tools.tool_calls(view, ctx_late, {}) == 0
    assert ctx_late.findings == []

    # history.final does not skip missing tools; outcome=None with duplicate call -> "was called"
    view.closed_us = None
    view.tools = {3: inv_open}
    view.invocation_of = {"c-open": inv_open}
    open_item = {"type": "function_call", "call_id": "c-open"}
    ctx_hist = M2Context(
        "final",
        {"seq": 12, "t_us": 300, "kind": "history.final", "data": {}},
        [open_item, open_item],
        [],
        holds([]),
    )
    assert m2_tools.tool_calls(view, ctx_hist, {}) == 0
    assert any("was called before this context" in f.detail for f in ctx_hist.findings)

    # asked_agent None does NOT skip a finished tool on llm.request
    inv_fin = ToolInvocation(
        4,
        "fin",
        "c-fin",
        {"seq": 6, "t_us": 110, "source": "world"},
        outcome={
            "seq": 7,
            "t_us": 120,
            "kind": "tool.returned",
            "source": "world",
            "data": {"output": "ok", "text": "ok", "handoff": False, "expects_reply": True},
        },
    )
    view.tools = {4: inv_fin}
    view.invocation_of = {"c-fin": inv_fin}
    view.request_of["c-fin"] = mc
    ctx_no_skip = M2Context(
        "call 2",
        {"seq": 12, "t_us": 300, "kind": "llm.request", "data": {"agent": "B", "items": []}},
        [],
        [],
        holds([]),
    )
    m2_tools.tool_calls(view, ctx_no_skip, {})
    assert any(f.rule == "rule d" for f in ctx_no_skip.findings)

    # l1.py: open_deadline None on closed run, stalled default reason, hangup == speech.start
    assert l1_mod.open_deadline(fixed[:-1], fixed[-1]["t_us"]) is None
    stalled_events = copy.deepcopy(fixed)
    stalled_events[-1]["data"] = {"stalled": True, "stalled_reason": ""}
    stalled_rep = l1_mod.check(View(stalled_events), parse("L1", {}))
    assert any(
        f.rule == "stalled" and f.detail == "the run did not settle within the drain timeout"
        for v in stalled_rep.verdicts
        for f in v.findings
    )

    vh = View(barge)
    s0 = vh.speeches[0]
    pol = parse("L1", {})
    vh.hangup = None
    deadline0 = l1_mod._Budget(vh, pol, s0).settle(None, 0)[1]
    vh.__dict__.pop("hangup_us", None)
    vh.hangup = {"t_us": deadline0, "seq": 999}
    u_hang = Utterance(
        1,
        {"seq": s0.delivery["seq"] + 1, "data": {"started_us": deadline0, "ttfb_us": 0}},
        None,
        0,
        ["hi"],
        [1],
    )
    sp_hang = Spoken(
        "k-h",
        {"utterance": 1},
        ["hi"],
        {"seq": s0.delivery["seq"] + 1, "t_us": deadline0},
        None,
        [u_hang],
    )
    vh.spoken = [sp_hang]
    p_hang = Playout("k-h", [u_hang], first_started_us=deadline0, first_audible_us=None)
    vh.playouts = {"k-h": p_hang}
    trace_h, step_h = l1_mod._evaluate_turn(vh, pol, s0, [], list(vh.calls.values()))
    assert step_h[1] == l1_mod.MET and step_h[2] == deadline0 and trace_h.used
    # exact first_audible_us == speech.start boundary
    p_aud = Playout("k-h", [u_hang], first_started_us=s0.start, first_audible_us=s0.start)
    vh.playouts = {"k-h": p_aud}
    _t_a, step_a = l1_mod._evaluate_turn(vh, pol, s0, [], list(vh.calls.values()))
    assert step_a[1] == l1_mod.MET and step_a[2] == s0.start


def test_m2_same_instant_tie_distinguishes_prior_turn_followup_and_half_drop(fixed):
    # 1. Half-drop on LiveKit: stripping function_call_output while keeping function_call
    # fails M2/rule d even when tool.returned ties with a genuinely new user turn's request.
    half_dropped = _returns_at(copy.deepcopy(fixed), 2, before=True)
    items2 = context(half_dropped, 2)
    items2.remove(shown(half_dropped, 2, "function_call_output"))
    assert _broken(check(half_dropped), "call 2") == ["rule d"]

    # 2. mid_short (W1): if speech 1 was already present in an earlier intermediate request
    # while the slow tool was still running, a follow-up request at tool.returned's instant
    # is NOT a new turn and is owed the tool's call + output.
    mid_short = _returns_at(copy.deepcopy(fixed), 2, before=True)
    req2 = next(e for e in mid_short if e["kind"] == "llm.request" and e["data"]["call"] == 2)
    vad_end_idx = next(
        i
        for i, e in enumerate(mid_short)
        if e["kind"] == "user.vad_end" and e["data"]["speech"] == 1
    )
    # Insert an intermediate call 99 at 6.3 s (before vad_end at 6.5 s) that already saw speech 1.
    inter_req = {
        **copy.deepcopy(req2),
        "t_us": 6_300_000,
        "data": {
            **copy.deepcopy(req2["data"]),
            "call": 99,
            "handle": 99,
            "items": [
                i
                for i in copy.deepcopy(req2["data"]["items"])
                if i.get("type") not in ("function_call", "function_call_output")
            ],
        },
    }
    inter_resp = {
        "schema": mid_short[0]["schema"],
        "t_us": 6_300_000,
        "source": "llm",
        "kind": "llm.response",
        "data": {
            "call": 99,
            "text": "Hold on.",
            "tool_calls": [],
            "claims": [],
            "ttft_us": 50_000,
            "duration_us": 100_000,
            "usage": {"input_tokens": 10, "output_tokens": 3},
        },
    }
    mid_short[vad_end_idx:vad_end_idx] = [inter_req, inter_resp]
    seal(mid_short)
    assert _broken(check(_without_the_call(mid_short, 2)), "call 2") == ["rule d"]


def test_l1_interval_union_parallel_writes_background_clip_and_http_waits(fixed):
    from earful.core.checker import l1_faults

    assert l1_faults.union_us([(3_000_000, 5_000_000), (3_000_000, 5_000_000)]) == 2_000_000
    assert l1_faults.union_us([(3_000_000, 5_000_000), (5_000_000, 7_000_000)]) == 4_000_000
    assert l1_faults.union_us([(5_000_000, 3_000_000)]) == 0

    # Parallel writes in one tool: two overlapping 2.0 s writes give 2.0 s union, not 4.0 s sum.
    par = copy.deepcopy(fixed)
    req1 = of(par, "effect.requested")
    com1 = of(par, "effect.committed")
    ret1 = of(par, "tool.returned")
    req1["data"]["latency_us"] = 1_500_000
    com1["t_us"] = req1["t_us"] + 1_500_000
    req2_ev = {
        **copy.deepcopy(req1),
        "data": {**copy.deepcopy(req1["data"]), "request": 2, "latency_us": 1_500_000},
    }
    com2_ev = {
        **copy.deepcopy(com1),
        "data": {**copy.deepcopy(com1["data"]), "request": 2, "receipt": "R2"},
    }
    ret1["t_us"] = req1["t_us"] + 1_500_000
    par = _by_time([*par, req2_ev, com2_ev])
    v_par = View(par)
    assert l1_faults.tool_wait_us(v_par, list(v_par.tools.values())) == 1_500_000

    # Unawaited background write completing AFTER tool.returned gets clipped at tool.returned.
    bg = copy.deepcopy(fixed)
    bg_req = of(bg, "effect.requested")
    bg_com = of(bg, "effect.committed")
    bg_req["data"]["latency_us"] = 4_000_000
    bg.remove(bg_com)
    bg_com["t_us"] = 7_000_000
    bg = _by_time([*bg, bg_com])
    v_bg = View(bg)
    assert l1_faults.tool_wait_us(v_bg, list(v_bg.tools.values())) == 0

    # HTTP-backed effect & standalone HTTP request faults (client_closed, reset, drop, stall)
    base_http = copy.deepcopy(fixed)
    ret_ev = of(base_http, "tool.returned")
    ret_ev["t_us"] = 4_000_000  # 1.0 s tool window (3.0 s -> 4.0 s)
    eff_req = of(base_http, "effect.requested")
    eff_req["data"]["http"] = 1
    eff_req["data"]["latency_us"] = 2_000_000
    base_http.remove(of(base_http, "effect.committed"))
    http_req_1 = {
        "schema": base_http[0]["schema"],
        "t_us": 3_000_000,
        "source": "backend",
        "kind": "http.requested",
        "data": {
            "request": 1,
            "connection": 1,
            "client": "httpx",
            "method": "POST",
            "url": "https://api.example/book",
            "status": 500,
            "latency_us": 2_000_000,
            "tool": 1,
        },
    }

    # 1. http.client_closed clips wait at client close instant (3.4 s -> 400 ms)
    closed_ev = {
        "schema": base_http[0]["schema"],
        "t_us": 3_400_000,
        "source": "backend",
        "kind": "http.client_closed",
        "data": {"request": 1, "connection": 1},
    }
    v_closed = View(_by_time([*copy.deepcopy(base_http), copy.deepcopy(http_req_1), closed_ev]))
    assert l1_faults.tool_wait_us(v_closed, list(v_closed.tools.values())) == 400_000

    # 2. http.connection_reset credits wait until reset injection (3.35 s -> 350 ms)
    reset_ev = {
        "schema": base_http[0]["schema"],
        "t_us": 3_350_000,
        "source": "world",
        "kind": "provider.fault_injected",
        "data": {"of": "http.connection_reset", "nth": 1, "us": 350_000},
    }
    v_reset = View(_by_time([*copy.deepcopy(base_http), copy.deepcopy(http_req_1), reset_ev]))
    assert l1_faults.tool_wait_us(v_reset, list(v_reset.tools.values())) == 350_000

    # 3. backend.drop & backend.stall declared faults
    drop_ev = copy.deepcopy(base_http)
    drop_ev[0]["data"]["scenario"]["faults"] = [{"of": "backend.drop", "nth": 1, "us": 250_000}]
    v_drop = View(_by_time([*drop_ev, copy.deepcopy(http_req_1)]))
    assert l1_faults.tool_wait_us(v_drop, list(v_drop.tools.values())) == 250_000

    stall_ev = copy.deepcopy(base_http)
    stall_ev[0]["data"]["scenario"]["faults"] = [{"of": "backend.stall", "nth": 1, "us": None}]
    v_stall = View(_by_time([*stall_ev, copy.deepcopy(http_req_1)]))
    assert l1_faults.tool_wait_us(v_stall, list(v_stall.tools.values())) == 1_000_000

    # 4. Standalone non-effect HTTP GET request with http.connection_aborted / http.client_closed
    read_only = copy.deepcopy(fixed)
    of(read_only, "tool.returned")["t_us"] = 4_000_000
    read_only.remove(of(read_only, "effect.requested"))
    read_only.remove(of(read_only, "effect.committed"))
    abort_inj = {
        "schema": read_only[0]["schema"],
        "t_us": 3_300_000,
        "source": "world",
        "kind": "provider.fault_injected",
        "data": {"of": "http.connection_aborted", "nth": 1, "us": 300_000},
    }
    v_ro_abort = View(_by_time([*copy.deepcopy(read_only), copy.deepcopy(http_req_1), abort_inj]))
    assert l1_faults.tool_wait_us(v_ro_abort, list(v_ro_abort.tools.values())) == 300_000

    v_ro_closed = View(_by_time([*copy.deepcopy(read_only), copy.deepcopy(http_req_1), closed_ev]))
    assert l1_faults.tool_wait_us(v_ro_closed, list(v_ro_closed.tools.values())) == 400_000

    # 5. semantic_vad turn_fault_us credits silence above base end_of_turn_us
    sem = copy.deepcopy(fixed)
    sem[0]["data"]["scenario"]["session"]["extra_options"] = {
        "realtime_turn_detection": {"type": "semantic_vad", "eagerness": "low"}
    }
    sem[0]["data"]["scenario"]["speeches"][0]["transcript"] = "Book a table and"
    of(sem, "user.transcript_final", 0)["data"]["text"] = "Book a table and"
    v_sem = View(seal(sem))
    assert l1_faults.turn_fault_us(v_sem, v_sem.speeches[0], []) == 1_450_000


def test_m1_and_m2_accept_tts_filtered_markdown_emoji_and_markup_surface_forms(fixed):
    from earful.core.checker.wording import strip_tts_markup

    # Math inequalities (<12, >65) stay intact while XML/SSML/TTS markup tags strip cleanly.
    assert (
        strip_tts_markup("Guests <12 or >65 get a discount.") == "Guests <12 or >65 get a discount."
    )
    assert (
        strip_tts_markup('Wait <break time="500ms"/> one <speed ratio="1.2">moment</speed>.')
        == "Wait one moment."
    )

    # Reply 2 in `fixed` is uncut ("Your table is booked."). Replace llm.response.text with
    # markdown + emoji + TTS markup while TTS synthesizes the 4 clean spoken words.
    styled = copy.deepcopy(fixed)
    raw_styled = 'Your 🎉 <break time="200ms"/> **table** is *booked.*'
    resp2 = next(e for e in styled if e["kind"] == "llm.response" and e["data"]["call"] == 2)
    resp2["data"]["text"] = raw_styled
    resp2["data"]["claims"] = []

    # Both raw remembered text and TTS-cleaned remembered text pass M1 (rules 1-5) and M2 (rule c).
    for remembered_text in (raw_styled, "Your table is booked."):
        ev = copy.deepcopy(styled)
        of(ev, "memory.committed", 1)["data"]["item"]["text"] = remembered_text
        of(ev, "memory.committed", 1)["data"]["item"]["parts"] = [
            {"call": 2, "from": 0, "to": len(remembered_text), "utterance": None}
        ]
        hist_item = [
            i for i in of(ev, "history.final")["data"]["items"] if i.get("role") == "assistant"
        ][-1]
        hist_item["text"] = remembered_text
        hist_item["parts"] = [{"call": 2, "from": 0, "to": len(remembered_text), "utterance": None}]
        rep = check(seal(ev))
        assert rep.valid, rep.invalid
        assert rep.outcome("M1") == PASS, rep.lines()
        assert rep.outcome("M2") == PASS, rep.lines()
        v2 = rep.results["M1"].verdicts[-1]
        assert v2.measures["words"] == 4 and v2.measures["played"] == 4
        assert v2.measures["contexts"][0]["drift_us"] == 0

    from earful.core.checker.wording import _align_raw_prefix_to_spoken

    assert _align_raw_prefix_to_spoken(["a", "b"], 0, 0, ["a", "b"]) == (0, 0)
    assert _align_raw_prefix_to_spoken(["a", "b"], 0, 1, ["a", "b"]) == (0, 1)
    assert _align_raw_prefix_to_spoken(["a", "b"], 2, 0, ["a", "b"]) == (2, 0)
    assert _align_raw_prefix_to_spoken(["a", "b"], 2, 1, ["a", "b"]) == (2, 0)
    assert _align_raw_prefix_to_spoken(["🎉", "**table**", "is"], 2, 1, ["table", "is"]) == (1, 1)
    assert _align_raw_prefix_to_spoken(["table", "is"], 1, 0, [" bullet", "table", "is"]) == (2, 0)
