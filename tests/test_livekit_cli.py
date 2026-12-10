"""The ``earful`` command on LiveKit scenarios: runs, searches, replays and cross-checks."""

import json
import re
import shutil
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from test_cli import BOOKED_TWICE, BUNDLES, CLEAN, GOLDEN, KEPT_3702, earful

from earful import __version__
from earful.cli import BROKEN, INTERNAL, NO_VERDICT, OK, REFUSED
from earful.core import bundle
from earful.core import case as cases
from earful.core.ledger import ledger_hash, read_jsonl, session_scope
from earful.core.schema import validate, validity
from earful.livekit import Case, ScriptedModel, UserSpeech, scenario, tool_returned, user_ever_said

VERSION = tuple(int(part) for part in lk.__version__.split(".")[:3])
HAS_3702 = VERSION < (1, 6, 6)
ELSEWHERE = GOLDEN / "lk-1.5.6.speak_over_new_turn.ledger.normalized.jsonl"


def test_a_rule_or_a_contract_that_does_not_exist_is_refused_before_anything_runs(
    capsys, monkeypatch, tmp_path
):
    def ran(source):
        raise AssertionError(f"{source} was built")

    monkeypatch.setattr("earful._adapters.select", ran)
    reference = "earful.livekit.cases:barge_in_mid_word"
    for refused in (
        ("check", CLEAN, "--allow", "Z9/rule"),
        ("check", CLEAN, "--require", "A9"),
        ("run", reference, "--allow", "nonsense"),
        ("run", reference, "--require", "A2/rule"),
        ("search", reference, "--allow", "A3"),
        ("search", reference, "--require", "Z9"),
        ("search", reference, "--keep", "Z9/rule", "--out", tmp_path),
    ):
        status, out, err = earful(capsys, *refused)
        assert status == REFUSED and out == "", refused
        rules, contracts = "one of: A1/rule, A1/in-flight", "are: A1, A2, A3, M1, M2, L1, L2"
        assert err.startswith("earful: no contract "), err
        assert (contracts if "--require" in refused else rules) in err, err
    assert list(tmp_path.iterdir()) == []


def test_a_required_contract_with_no_pass_or_fail_exits_3_and_says_why(capsys):
    assert earful(capsys, "check", CLEAN, "--require", "A2", "--require", "A3")[0] == OK
    status, out, _ = earful(capsys, "check", CLEAN, "--require", "A2", "--require", "A1")
    assert status == NO_VERDICT
    assert "\n   required   A1 was not exercised: the run has no speech that retires" in out
    assert "required   A2" not in out
    # A rule that broke outranks a contract that was not judged.
    assert earful(capsys, "check", BOOKED_TWICE, "--require", "A1")[0] == BROKEN
    reference = "earful.livekit.cases:barge_in_mid_word"
    assert earful(capsys, "run", reference, "--require", "L2")[0] == OK
    status, out, _ = earful(capsys, "run", reference, "--require", "A2")
    assert status == NO_VERDICT
    assert out.endswith(
        "\n\nrequired   A2 was not exercised: the run has no write request for a declared intent\n"
    )


def test_run_runs_the_scenario_and_writes_the_ledger_it_printed_the_hash_of(
    capsys, tmp_path, reference_ledger
):
    ledger = tmp_path / "out" / "run.jsonl"
    reference = "earful.livekit.cases:barge_in_mid_word"
    status, out, _ = earful(capsys, "run", reference, "--ledger", ledger)
    assert status == OK
    assert "case       barge_in_mid_word  (seed 0)" in out
    assert f"framework  livekit-agents {lk.__version__}" in out
    events = read_jsonl(ledger)
    assert validate(events) == [] and f"hash       {ledger_hash(events)}" in out
    assert ledger.read_text() == reference_ledger("barge_in_mid_word").read_text()


def test_run_exits_1_when_the_scenario_breaks_a_rule_as_it_does_from_a_saved_case(capsys, tmp_path):
    reference = "breaks:as_written_confirms_a_failed_booking"
    assert earful(capsys, "run", reference)[0] == OK
    saved = tmp_path / "failed.case.json"
    saved.write_text(json.dumps(cases.with_fault(scenario.default(reference), "backend.error", 1)))
    status, out, _ = earful(capsys, "run", reference, "--case", saved, "--json")
    assert status == BROKEN
    assert json.loads(out)["results"]["A3"]["outcome"] == "fail"
    assert earful(capsys, "run", reference, "--case", saved, "--allow", "A3/rule")[0] == OK


def test_a_saved_case_runs_with_its_own_seed_and_a_different_one_is_refused(capsys, tmp_path):
    reference = "breaks:as_written_confirms_a_failed_booking"
    saved = tmp_path / "seeded.case.json"
    saved.write_text(json.dumps(scenario.default(reference, 7)))
    status, out, _ = earful(capsys, "run", reference, "--case", saved)
    assert status == OK and "(seed 7)" in out
    assert earful(capsys, "run", reference, "--case", saved, "--seed", "7")[0] == OK
    for command in ("run", "search", "crosscheck"):
        status, _, err = earful(capsys, command, reference, "--case", saved, "--seed", "0")
        assert status == REFUSED and "the case holds seed 7 and seed=0 was asked for" in err


def test_a_fault_on_a_write_the_run_never_makes_is_named(capsys, tmp_path):
    reference = "breaks:as_written_confirms_a_failed_booking"
    saved = tmp_path / "late.case.json"
    saved.write_text(json.dumps(cases.with_fault(scenario.default(reference), "backend.error", 9)))
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # the command says it once, on its own line
        status, out, _ = earful(capsys, "run", reference, "--case", saved)
    assert status == OK and "\nunapplied  backend.error 9: the run made 1 write(s)\n" in out
    status, out, _ = earful(capsys, "run", reference, "--case", saved, "--json")
    assert json.loads(out)["unapplied"] == ["backend.error 9: the run made 1 write(s)"]
    import earful.livekit as adapter

    with pytest.warns(UserWarning, match=r"never applied: backend.error 9: the run made 1 write"):
        adapter.run(reference, data=json.loads(saved.read_text()))
    assert "unapplied" not in earful(capsys, "run", reference)[1]


def test_a_case_made_for_another_scenario_is_refused(capsys, tmp_path):
    made_for = "breaks:as_written_reads_the_error"
    saved = tmp_path / "other.case.json"
    saved.write_text(json.dumps(scenario.default(made_for)))
    reference = "breaks:as_written_confirms_a_failed_booking"
    said = f"the case was made for the scenario {made_for!r}, and {reference!r} was given"
    for command in ("run", "search", "crosscheck"):
        status, _, err = earful(capsys, command, reference, "--case", saved)
        assert status == REFUSED and said in err, command
    assert earful(capsys, "run", made_for, "--case", saved)[0] == OK


def test_a_scenario_or_a_case_that_does_not_exist_is_refused(capsys, tmp_path):
    status, _, err = earful(capsys, "run", "earful.livekit.cases:nope")
    assert status == REFUSED and "no scenario 'earful.livekit.cases:nope'" in err
    bad = tmp_path / "bad.case.json"
    bad.write_text('{"schema": "earful.case/0"}')
    status, _, err = earful(capsys, "run", "breaks:host", "--case", bad)
    assert status == REFUSED and "is not an earful.case/1 document" in err
    assert earful(capsys, "run", "breaks:host", "--case", tmp_path / "none.json")[0] == REFUSED


MISTAKES = """
import functools

import livekit.agents as lk

from earful.livekit import Case, ScriptedModel, UserSpeech
from earful.livekit.cases import barge_in_mid_word

model = ScriptedModel().otherwise(say="Hello.")


def needs(party_size):
    return barge_in_mid_word()


def raises():
    raise RuntimeError("the fixtures are missing")


host_for_four = functools.partial(needs, 4)


def misspelt():
    return Case(name="host", agent=lk.Agent, speechs=[], policy=model)


def instance():
    case = barge_in_mid_word()
    case.agent = lk.Agent(instructions="You are a restaurant host.")
    return case


def mode():
    case = barge_in_mid_word()
    case.backend_mode = "idempotent"
    return case


def backwards():
    case = barge_in_mid_word()
    case.speeches = [UserSpeech(start=2.5, end=0.5, transcript="Hello.")]
    return case
"""


@pytest.fixture
def mistakes(tmp_path, monkeypatch):
    (tmp_path / "mistakes.py").write_text(MISTAKES)
    (tmp_path / "half_written.py").write_text("def booking(:\n    pass\n")
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "mistakes", raising=False)


_NAMED = "a scenario is named module:function, such as test_booking:booking; got"


_NOT_ONE = "is not a function that takes no arguments and returns a Case"


@pytest.mark.parametrize(
    ("reference", "said"),
    [
        ("mistakes:model", f"scenario 'mistakes:model' {_NOT_ONE}: model is of type ScriptedModel"),
        ("mistakes:needs", f"scenario 'mistakes:needs' {_NOT_ONE}: needs needs arguments"),
        ("mistakes", f"{_NAMED} 'mistakes'"),
        ("mistakes:", f"{_NAMED} 'mistakes:'"),
        ("half_written:booking", "SyntaxError: invalid syntax (half_written.py, line 1)"),
        ("mistakes:raises", "RuntimeError: the fixtures are missing (mistakes.py, line 17)"),
        ("mistakes:misspelt", "TypeError: Case.__init__() got an unexpected keyword argument"),
        ("mistakes:instance", "got an object of Agent. Write agent=lambda: Agent(...)"),
        ("mistakes:mode", "unknown backend mode 'idempotent'; choose from ['plain', 'keyed']"),
        ("mistakes:backwards", "the speech at 2.5 s ends at 0.5 s; a speech ends after it starts"),
    ],
)
def test_a_common_mistake_in_a_scenario_is_refused_in_one_line(capsys, mistakes, reference, said):
    status, out, err = earful(capsys, "run", reference)
    assert status == REFUSED and out == ""
    assert err.startswith("earful: ") and said in err and len(err.splitlines()) == 1
    if "Error: " in said:  # raised by the scenario's own code
        assert err.startswith(f"earful: scenario {reference!r} could not be built: ")
    status, out, err = earful(capsys, "search", reference, "--workers", "0")
    assert status == REFUSED and out == "" and len(err.splitlines()) == 1


def test_a_scenario_is_anything_its_module_names_that_can_be_called_with_no_arguments(
    capsys, mistakes
):
    status, out, _ = earful(capsys, "run", "mistakes:host_for_four")
    assert status == OK and "case       barge_in_mid_word" in out


def test_what_earful_itself_raises_while_a_scenario_is_built_is_not_made_a_refusal(
    capsys, monkeypatch
):
    from earful import _adapters

    monkeypatch.setattr(_adapters, "_ADAPTERS", None)  # select then fails in Earful's own code
    status, out, err = earful(capsys, "run", "earful.livekit.cases:barge_in_mid_word")
    assert status == INTERNAL and out == "" and "AttributeError" in err


CRASHES = """
import json

import livekit.agents as lk

from earful.core.timebase import to_us
from earful.livekit.cases import barge_in_mid_word


class NoDatabase(lk.Agent):
    def __init__(self):
        raise RuntimeError("no database")


class BadSettings(lk.Agent):
    def __init__(self):
        json.loads("{")


class MisusesEarful(lk.Agent):
    def __init__(self):
        to_us(None)


def _with(agent):
    case = barge_in_mid_word()
    case.agent = agent
    return case


def no_database():
    return _with(NoDatabase)


def bad_settings():
    return _with(BadSettings)


def misuses_earful():
    return _with(MisusesEarful)
"""


@pytest.fixture
def crashes(tmp_path, monkeypatch):
    (tmp_path / "crashes.py").write_text(CRASHES)
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "crashes", raising=False)


@pytest.mark.parametrize(
    "scenario, said",
    [
        ("no_database", "RuntimeError: no database (crashes.py, line 12)"),
        # Raised inside the standard library: the line is the scenario's that led there.
        ("bad_settings", "(char 1) (crashes.py, line 17)"),
    ],
)
def test_a_scenario_whose_own_code_raises_during_a_run_is_refused_in_one_line(
    capsys, crashes, scenario, said
):
    for command in (("run",), ("crosscheck", "--runs", "1")):
        status, out, err = earful(capsys, *command, f"crashes:{scenario}")
        assert status == REFUSED and out == "", err
        assert len(err.splitlines()) == 1 and err.endswith(f"{said}\n")
        assert err.startswith(f"earful: scenario 'crashes:{scenario}' could not be run: ")


def test_what_earful_itself_raises_during_a_run_is_not_made_a_refusal(capsys, crashes, monkeypatch):
    status, out, err = earful(capsys, "run", "crashes:misuses_earful")
    assert status == INTERNAL and out == "" and "TypeError" in err and "NoneType" in err
    monkeypatch.setattr("earful.scripted.kernel.run.validity", None)  # no code of the scenario's
    status, out, err = earful(capsys, "run", "earful.livekit.cases:barge_in_mid_word")
    assert status == INTERNAL and out == "" and "TypeError" in err and "not callable" in err


class _NoDatabase(lk.Agent):
    def __init__(self):
        raise RuntimeError("no database")


def test_a_kept_failure_whose_scenario_raises_when_it_is_run_is_refused_in_one_line(
    capsys, tmp_path, monkeypatch
):
    from earful.livekit import cases as shipped

    def crashes_when_run(build=shipped.book_then_interrupt):
        case = build()
        case.agent = _NoDatabase
        return case

    kept = tmp_path / "kept"
    shutil.copytree(KEPT_3702, kept)
    monkeypatch.setattr(shipped, "book_then_interrupt", crashes_when_run)
    status, out, err = earful(capsys, "crosscheck", kept)
    assert status == REFUSED and out == "", err
    assert len(err.splitlines()) == 1 and err.startswith(
        "earful: scenario 'earful.livekit.cases:book_then_interrupt' could not be run: "
        "RuntimeError: no database (test_livekit_cli.py, line "
    )
    # TD13: replay records a raising run as an invalid replay (NO_VERDICT) instead of crashing.
    status, out, err = earful(capsys, "replay", kept)
    assert status == NO_VERDICT and "RuntimeError: no database" in out and err == ""


def test_a_kept_failure_whose_scenario_no_longer_builds_is_refused_in_one_line(
    capsys, tmp_path, monkeypatch
):
    kept = tmp_path / "kept"
    shutil.copytree(KEPT_3702, kept)
    monkeypatch.setattr("earful.livekit.cases.book_then_interrupt", lambda: 1 / 0)
    for command in ("replay", "crosscheck"):
        status, out, err = earful(capsys, command, kept)
        assert status == REFUSED and out == ""
        assert len(err.splitlines()) == 1 and err.startswith(
            "earful: scenario 'earful.livekit.cases:book_then_interrupt' could not be built: "
            "ZeroDivisionError: division by zero (test_livekit_cli.py, line "
        )


@pytest.mark.slow
def test_search_finds_the_break_keeps_it_and_the_kept_bundle_replays(capsys, tmp_path):
    reference = "breaks:as_written_confirms_a_failed_booking"
    narrow = ("--variables", "none", "--no-words", "--workers", "0")
    status, out, _ = earful(capsys, "search", reference, *narrow)
    assert status == BROKEN
    assert out.startswith(f"book_then_interrupt on livekit-agents {lk.__version__}: ")
    assert "A3/rule  in " in out and "changed: backend." in out
    (runs,) = re.findall(r"^    (\d+) run\(s\): (.*)$", out, re.MULTILINE)
    spent = dict(reversed(part.split(" ", 1)) for part in runs[1].split(", "))
    assert list(spent) == [
        "to find where to put things",
        "for the cases",
        "to measure the failures",
    ]
    assert int(runs[0]) == sum(map(int, spent.values()))
    # A label with a comma of its own stays one label.
    (also,) = re.findall(r"^    also by changing: (.*)$", out, re.MULTILINE)
    assert "backend.timeout 1, commit first + backend.latency 1" in also.split("; ")
    assert earful(capsys, "search", reference, *narrow, "--allow", "A3/rule")[0] == OK

    kept = ("--keep", "A3/rule", "--keep", "A2/rule", "--out", tmp_path)
    status, out, _ = earful(capsys, "search", reference, *narrow, *kept, "--no-windows", "--json")
    summary = json.loads(out)
    assert status == BROKEN and summary["scenario"] == reference
    assert list(summary["bundles"]) == ["A3/rule"]  # no case broke A2/rule: nothing to keep
    # The reduction's runs are the bundle's, and the search's own count leaves them out.
    assert summary["bundles"]["A3/rule"]["reduction"]["runs"] > 0
    assert "reduce" not in summary["runs_by_purpose"]
    assert summary["runs"] == sum(summary["runs_by_purpose"].values())
    # The kept rule is measured although --no-windows was given.
    assert summary["found"]["A3/rule"]["windows"]
    assert summary["found"]["A3/rule"]["instants_only"] is False
    directory = Path(summary["bundles"]["A3/rule"]["directory"])
    assert directory == tmp_path / (
        f"lk-{lk.__version__}.as_written_confirms_a_failed_booking.A3-rule"
    )
    status, out, _ = earful(capsys, "replay", directory, "--expect", "reproduced")
    assert status == OK and "breaks the rule       yes" in out
    assert "the ledger recorded   yes" in out and "scenario code changed no" in out
    assert earful(capsys, "replay", directory, "--expect", "clean")[0] == BROKEN

    status, out, _ = earful(
        capsys, "search", reference, *narrow, "--keep", "A2/rule", "--out", tmp_path
    )
    assert "not kept, since no case broke them: A2/rule" in out
    shutil.rmtree(directory)
    status, out, _ = earful(
        capsys, "search", reference, *narrow, "--keep", "A3/rule", "--out", tmp_path
    )
    assert re.search(
        rf"\nkept A3/rule in {re.escape(str(directory))}, reduced in \d+ more run\(s\)\n", out
    )


def test_a_failure_that_cannot_be_kept_is_said_after_what_the_search_found(
    capsys, monkeypatch, tmp_path
):
    def cannot(found, rule, directory, **options):
        raise ValueError("a case that does not repeat is not kept as a bundle")

    import earful.livekit as adapter

    monkeypatch.setattr(adapter, "keep", cannot)
    reference = "breaks:as_written_confirms_a_failed_booking"
    narrow = ("--variables", "none", "--no-words", "--workers", "0")
    kept = ("--keep", "A3/rule", "--out", tmp_path)
    status, out, err = earful(capsys, "search", reference, *narrow, *kept)
    assert status == BROKEN and "does not repeat" not in err and "A3/rule  in " in out
    assert out.endswith("\nnot kept A3/rule: a case that does not repeat is not kept as a bundle\n")
    status, out, _ = earful(capsys, "search", reference, *narrow, *kept, "--json")
    summary = json.loads(out)
    assert summary["bundles"] == {} and list(summary["not_kept"]) == ["A3/rule"]


def test_a_search_takes_its_wait_stretch_and_delay_limit_in_milliseconds(capsys, monkeypatch):
    from earful.core import search

    given, explore = [], search.explore

    def recorded(case, run, **options):
        given.append({k: options[k] for k in ("wait_us", "stretch_us", "delay_limit_us")})
        return explore(case, run, **options)

    monkeypatch.setattr(search, "explore", recorded)
    narrow = ("--variables", "none", "--faults", "backend.error", "--no-words", "--workers", "0")
    reference = "breaks:as_written_reads_the_error"
    timing = ("--pairs", "--wait-ms", "2500", "--stretch-ms", "2000", "--delay-limit-ms", "8000")
    assert earful(capsys, "search", reference, *narrow, *timing)[0] == OK
    assert given == [{"wait_us": 2_500_000, "stretch_us": 2_000_000, "delay_limit_us": 8_000_000}]
    status, _, err = earful(capsys, "search", reference, *narrow, "--wait-ms", "-1")
    assert status == REFUSED and "wait_us is a number of microseconds, at least 0" in err


def test_a_search_asked_for_what_there_is_not_starts_no_worker(capsys, monkeypatch):
    started = []
    monkeypatch.setattr(scenario, "pool", lambda workers=None: started.append(workers))
    status, _, err = earful(capsys, "search", "breaks:host", "--variables", "speech.colour")
    assert status == REFUSED and "unknown variables" in err and started == []


def test_a_search_starts_a_worker_per_processor_or_as_many_as_the_environment_says(
    capsys, monkeypatch
):
    started = []

    def counted(workers=None):
        started.append(workers)
        raise PermissionError(13, "Permission denied")  # the search then runs in this process

    monkeypatch.setattr(scenario, "pool", counted)
    monkeypatch.setattr("os.cpu_count", lambda: 6)
    narrow = ("--variables", "none", "--faults", "backend.error", "--no-words")
    reference = "breaks:as_written_reads_the_error"
    monkeypatch.delenv("EARFUL_WORKERS", raising=False)
    assert earful(capsys, "search", reference, *narrow)[0] == OK
    monkeypatch.setenv("EARFUL_WORKERS", "2")
    assert earful(capsys, "search", reference, *narrow)[0] == OK
    assert earful(capsys, "search", reference, *narrow, "--workers", "3")[0] == REFUSED
    assert started == [6, 2, 3]
    monkeypatch.setenv("EARFUL_WORKERS", "-4")
    status, _, err = earful(capsys, "search", reference, *narrow)
    assert status == REFUSED and "EARFUL_WORKERS is a number of processes" in err


def test_a_search_that_could_judge_nothing_it_tried_exits_3_and_gives_the_reasons(
    capsys, monkeypatch
):
    import earful.livekit as adapter
    from earful.core.search import CaseRefused, explore

    def searched(source, **options):
        start = source.default()

        def run(case):
            if case == start:
                return read_jsonl(CLEAN)
            raise CaseRefused("this adapter cannot fail a write")

        return explore(start, run, variables=(), faults=["backend.error"])

    monkeypatch.setattr(adapter, "explore", searched)
    reference = "earful.livekit.cases:book_then_interrupt"
    status, out, _ = earful(capsys, "search", reference, "--workers", "0")
    assert status == NO_VERDICT
    assert out.endswith(
        ": 1 cases tried, 0 judged, 0 contract rule(s) broken\n"
        f"{session_scope(read_jsonl(CLEAN)[0]['data'])}\n"
        "    2 run(s): 2 to find where to put things\n\n"
        "not judged: 1 of 1 cases, which leaves the search with no result\n"
        "    1 refused: this adapter cannot fail a write\n"
        "        such as backend.error 1\n\n"
        "not read: 1 run(s) made to find where to put things could not be judged, so the "
        "cases they would place were not tried\n"
        "    backend.error 1: refused: this adapter cannot fail a write\n"
    )
    status, out, _ = earful(capsys, "search", reference, "--workers", "0", "--json")
    assert status == NO_VERDICT and json.loads(out)["not_judged"][0]["cases"] == 1


def test_a_search_in_which_a_case_raised_exits_3_and_says_that_this_is_why(capsys, monkeypatch):
    import earful.livekit as adapter
    from earful.core.search import explore

    def searched(source, **options):
        start = source.default()

        def run(case):
            if any(fault["of"] == "backend.drop" for fault in case["faults"]):
                raise RuntimeError("the reservation service is down")
            return read_jsonl(CLEAN)

        return explore(start, run, variables=(), faults=["backend.error", "backend.drop"])

    monkeypatch.setattr(adapter, "explore", searched)
    reference = "earful.livekit.cases:book_then_interrupt"
    status, out, _ = earful(capsys, "search", reference, "--workers", "0")
    assert status == NO_VERDICT
    assert ": 2 cases tried, 1 judged, 0 contract rule(s) broken\n" in out
    assert out.endswith(
        "    L2      1     0     0     0  Interruption\n\n"
        "not judged: 1 of 2 cases; the search fails, since 1 raised\n"
        "    1 error: RuntimeError: the reservation service is down\n"
        "        such as backend.drop 1\n\n"
        "not read: 1 run(s) made to find where to put things could not be judged, so the "
        "cases they would place were not tried; the search fails\n"
        "    backend.drop 1: error: RuntimeError: the reservation service is down\n"
    )
    status, out, _ = earful(capsys, "search", reference, "--workers", "0", "--json")
    assert status == NO_VERDICT and json.loads(out)["error"] == 1
    assert json.loads(out)["not_read"] == [
        {
            "run": "backend.drop 1",
            "why": "error",
            "reason": "RuntimeError: the reservation service is down",
        }
    ]


def test_where_workers_cannot_be_started_the_search_runs_in_this_process_unless_told_a_number(
    capsys, monkeypatch
):
    def refused(workers=None):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(scenario, "pool", refused)
    monkeypatch.delenv("EARFUL_WORKERS", raising=False)  # the default, one per processor
    narrow = ("--variables", "none", "--faults", "backend.error", "--no-words")
    reference = "breaks:as_written_reads_the_error"
    status, out, err = earful(capsys, "search", reference, *narrow)
    assert status == OK and "0 contract rule(s) broken" in out
    assert "cannot be started here" in err and "Searching in this process." in err
    status, out, err = earful(capsys, "search", reference, *narrow, "--workers", "2")
    assert status == REFUSED and out == "" and "cannot be started here" in err
    assert earful(capsys, "search", reference, *narrow, "--workers", "0")[0] == OK


def test_replay_of_a_committed_bundle_says_whether_this_release_still_has_the_defect(capsys):
    status, out, _ = earful(capsys, "replay", KEPT_3702, "--json")
    outcome = json.loads(out)
    assert status == OK  # without --expect, either outcome is a result
    assert outcome["predicate"] == "A2/rule" and outcome["repeatable"]
    assert outcome["reproduced"] is HAS_3702
    assert outcome["replayed_on"]["version"] == lk.__version__
    expected, other = ("reproduced", "clean") if HAS_3702 else ("clean", "reproduced")
    status, text, _ = earful(capsys, "replay", KEPT_3702, "--expect", expected)
    assert status == OK
    assert text.splitlines()[0] == ("A2/rule (Duplicate side effect), kept on livekit-agents 1.5.6")
    assert earful(capsys, "replay", KEPT_3702, "--expect", other)[0] == BROKEN


def test_replay_that_could_not_be_judged_has_no_verdict_whatever_was_expected(capsys, monkeypatch):
    clean, broken = read_jsonl(CLEAN), read_jsonl(BOOKED_TWICE)
    runs = []

    def stand_in(*ledgers):
        runs[:] = ledgers * 3
        monkeypatch.setattr(scenario, "run", lambda data: runs.pop(0))

    for expect in ((), ("--expect", "clean"), ("--expect", "reproduced")):
        stand_in(clean[:-1])  # a run with no end is not valid evidence
        status, out, _ = earful(capsys, "replay", KEPT_3702, *expect)
        assert status == NO_VERDICT
        assert "breaks the rule       not judged" in out and "  invalid: " in out
    stand_in(clean[:-1])
    outcome = json.loads(earful(capsys, "replay", KEPT_3702, "--json")[1])
    assert (outcome["judged"], outcome["reproduced"], outcome["clean"]) == (False, False, False)
    assert outcome["repeatable"] and outcome["invalid"]

    stand_in(clean)
    status, out, _ = earful(capsys, "replay", KEPT_3702, "--expect", "clean")
    assert status == OK and "breaks the rule       no\n" in out and "invalid" not in out
    assert "  A2 gave               pass\n" in out and "other rules" not in out
    stand_in(clean)
    outcome = json.loads(earful(capsys, "replay", KEPT_3702, "--json")[1])
    assert (outcome["judged"], outcome["reproduced"], outcome["clean"]) == (True, False, True)
    stand_in(broken)
    status, out, _ = earful(capsys, "replay", KEPT_3702, "--expect", "clean")
    assert status == BROKEN and "breaks the rule       yes\n" in out

    stand_in(read_jsonl(ELSEWHERE))  # A2 has nothing to judge, and L2 rule b breaks
    status, out, _ = earful(capsys, "replay", KEPT_3702, "--expect", "clean")
    assert status == NO_VERDICT and "breaks the rule       not judged\n" in out
    assert "  A2 gave               not_exercised\n  other rules broken    L2/rule b\n" in out
    stand_in(read_jsonl(ELSEWHERE))
    outcome = json.loads(earful(capsys, "replay", KEPT_3702, "--json")[1])
    assert (outcome["judged"], outcome["clean"]) == (False, False)
    assert outcome["contract_outcomes"] == ["not_exercised"] * 3
    assert outcome["other_rules_broken"] == ["L2/rule b"]
    stand_in(clean[:-1], clean, clean)
    out = earful(capsys, "replay", KEPT_3702)[1]
    assert "  A2 gave               not valid evidence, pass, pass\n" in out
    from test_search import _blind

    stand_in(_blind(clean))  # the write left Earful's backend: A2's evidence is lost
    status, out, _ = earful(capsys, "replay", KEPT_3702, "--expect", "clean")
    assert status == NO_VERDICT
    assert "  A2 gave               unobservable (outside-backend)\n" in out
    stand_in(_blind(clean))
    assert json.loads(earful(capsys, "replay", KEPT_3702, "--json")[1])["contract_codes"] == [
        "outside-backend"
    ]

    stand_in(broken, clean, clean)  # runs that differ show nothing either
    status, out, _ = earful(capsys, "replay", KEPT_3702, "--expect", "clean")
    assert status == NO_VERDICT and "breaks the rule       in some runs\n" in out
    status, _, err = earful(capsys, "replay", KEPT_3702, "--repeats", "0")
    assert status == REFUSED and err == "earful: a replay makes at least one run; got repeats=0\n"


def test_replay_says_what_it_could_not_verify_and_which_earful_kept_the_bundle(
    capsys, tmp_path, monkeypatch
):
    monkeypatch.setattr(scenario, "run", lambda data: read_jsonl(CLEAN))
    kept = tmp_path / "kept"
    shutil.copytree(KEPT_3702, kept)
    manifest = json.loads((kept / "manifest.json").read_text())

    def replayed(earful_version, digests):
        manifest["environment"] = {"earful": earful_version} if earful_version else {}
        if not digests:  # as a bundle written before manifests recorded them
            del manifest["original"]["case_digest"], manifest["minimal"]["case_digest"]
        (kept / "manifest.json").write_text(json.dumps(manifest))
        out = earful(capsys, "replay", kept)[1]
        return out, json.loads(earful(capsys, "replay", kept, "--json")[1])

    out, outcome = replayed(__version__, digests=True)
    assert "not verified" not in out and "kept with" not in out
    assert outcome["unverified"] == [] and outcome["kept_with_earful"] == __version__
    out, outcome = replayed(None, digests=True)  # a bundle that does not say
    assert "kept with" not in out and outcome["kept_with_earful"] is None
    out, outcome = replayed("0.0.1", digests=False)
    assert (
        "  not verified: original.case.json and minimal.case.json "
        "(the manifest records no digest of them)\n"
    ) in out
    assert f"  kept with Earful 0.0.1, replayed with Earful {__version__}\n" in out
    assert outcome["unverified"] == ["original.case.json", "minimal.case.json"]
    assert (outcome["kept_with_earful"], outcome["replayed_with_earful"]) == ("0.0.1", __version__)
    # A bundle kept under the contracts of 0.1.1 is replayed, and judged by today's.
    assert "kept under" not in out
    assert outcome["kept_under_contracts"] == outcome["judged_by_contracts"] == "earful.contracts/3"
    manifest["formats"]["contracts"] = "earful.contracts/1"
    out, outcome = replayed("0.1.1", digests=True)
    assert "  kept under earful.contracts/1, judged here by earful.contracts/3\n" in out
    assert outcome["kept_under_contracts"] == "earful.contracts/1"


@pytest.mark.slow
def test_crosscheck_runs_a_kept_failure_on_both_clocks_and_writes_every_ledger(capsys, tmp_path):
    """Whether the real-clock run agrees depends on the machine, so the tolerance is wide."""
    kept = BUNDLES / "lk-1.5.6.speak_over_new_turn.L2-rule-b"
    wide = ("--tolerance-ms", "2000", "--words", "40")
    status, out, _ = earful(capsys, "crosscheck", kept, "--runs", "1", *wide, "--out", tmp_path)
    assert status in (OK, BROKEN)  # a rule the real run does not break is a difference
    lines = out.splitlines()
    assert lines[0] == f"speak_over_new_turn on livekit-agents {lk.__version__}"
    assert lines[1].startswith("on the virtual clock it breaks ")
    assert "real-clock runs agree with the virtual run, within 2000 ms and 40 word(s)" in lines[2]
    assert "silence-based turn detection" in lines[3]
    assert lines[4].startswith("run 1: ")
    assert validity(read_jsonl(tmp_path / "virtual.ledger.jsonl")) == []
    assert validity(read_jsonl(tmp_path / "real-1.ledger.jsonl")) == [
        "the run was on the real clock"
    ]


def test_a_scenario_in_the_directory_the_command_is_run_from_is_found(tmp_path):
    """Unlike ``python -m``, the installed script has no working directory on its path."""
    (tmp_path / "my_scenarios.py").write_text(
        "from earful.livekit.cases import barge_in_mid_word\n\n\n"
        "def host():\n    return barge_in_mid_word()\n"
    )
    code = (
        "import sys\n"
        "sys.path[:] = [entry for entry in sys.path if entry not in ('', '.')]\n"
        "from earful.cli import main\n"
        "sys.exit(main(['run', 'my_scenarios:host']))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert done.returncode == 0, done.stderr
    assert "case       barge_in_mid_word" in done.stdout


def test_without_the_framework_ledgers_are_checked_and_a_run_is_refused_with_what_to_install():
    code = (
        "import sys\n"
        "sys.modules['livekit'] = None\n"  # any 'import livekit' now raises ImportError
        "from earful.cli import main\n"
        f"assert main(['check', {str(CLEAN)!r}]) == 0\n"
        f"assert main(['report', {str(CLEAN)!r}]) == 0\n"
        "assert main(['run', 'earful.livekit.cases:barge_in_mid_word']) == 2\n"
        "assert main(['init', 'myapp.agent:SupportAgent']) == 2\n"
        "assert not [m for m in sys.modules if m.startswith('earful.livekit.')]\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert 'pip install "earful[livekit]"' in done.stderr
    assert "cannot import module 'myapp.agent' for 'myapp.agent:SupportAgent'" in done.stderr


def test_run_exits_3_for_a_run_that_is_not_valid_evidence_and_still_writes_its_ledger(
    capsys, tmp_path
):
    ledger = tmp_path / "invalid.jsonl"
    status, out, _ = earful(capsys, "run", "breaks:host_with_no_rule_for_stop", "--ledger", ledger)
    assert status == NO_VERDICT and "invalid: " in out and "NoRule" in out
    assert read_jsonl(ledger)[-1]["kind"] == "run.end"


def test_a_search_asked_for_a_fault_or_a_variable_there_is_not_is_told_which_there_are(capsys):
    status, _, err = earful(capsys, "search", "breaks:host", "--faults", "backend.melts")
    assert status == REFUSED and err == (
        "earful: unknown faults ['backend.melts']; choose from "
        "['backend.error', 'backend.timeout', 'backend.drop', "
        "'backend.stall', 'backend.applied_then_error', "
        "'stt.trailing_interim', 'stt.revise', 'llm.stall', 'llm.cancelled_stream', "
        "'llm.tool_only', 'tts.drop_word_events', 'tts.burst', 'tts.stall', "
        "'tts.reconnect_delay', 'http.connection_reset', 'http.connection_aborted', "
        "'http.connection_refused', 'turn.early_eou', 'turn.late_eou', "
        "'user.mid_speech_hangup', 'client.duplicate_write', "
        "'session.close_with_write_pending']\n"
    )
    status, _, err = earful(capsys, "search", "breaks:host", "--variables", "speech.colour")
    assert status == REFUSED and err.startswith(
        "earful: unknown variables ['speech.colour']; choose from ['speech.position', "
    )


def test_keep_without_a_directory_and_a_search_of_no_scenario_are_refused(capsys):
    status, _, err = earful(capsys, "search", "breaks:host", "--keep", "L2/rule a")
    assert status == REFUSED and "--keep needs --out" in err
    assert earful(capsys, "search", "breaks:nope", "--workers", "0")[0] == REFUSED
    status, _, err = earful(capsys, "search", "breaks:host", "--variables", "speech.colour")
    assert status == REFUSED and "unknown variables" in err


def test_a_search_exits_3_when_the_case_as_given_has_no_pass_or_fail_for_a_required_contract(
    capsys,
):
    narrow = ("--variables", "none", "--faults", "backend.error", "--no-words", "--workers", "0")
    reference = "breaks:as_written_reads_the_error"
    assert earful(capsys, "search", reference, *narrow, "--require", "A2")[0] == OK
    status, out, _ = earful(capsys, "search", reference, *narrow, "--require", "A1")
    assert status == NO_VERDICT
    assert out.endswith(
        "\n\nrequired, with no pass or fail in the case as given:\n"
        "    A1 was not exercised: the run has no speech that retires an intent and whose "
        "transcript was delivered\n"
    )
    status, out, _ = earful(capsys, "search", reference, *narrow, "--require", "A1", "--json")
    assert status == NO_VERDICT and list(json.loads(out)["unjudged"]) == ["A1"]


def test_a_search_told_not_to_measure_says_which_rules_it_counts_unmeasured(capsys):
    narrow = ("--variables", "none", "--faults", "backend.error", "--no-words", "--workers", "0")
    reference = "breaks:as_written_confirms_a_failed_booking"
    status, out, _ = earful(capsys, "search", reference, *narrow, "--no-windows")
    assert status == BROKEN and out.endswith(
        "\n\nnot measured, so counted even if they break only at single instants: A3/rule\n"
    )
    status, out, _ = earful(capsys, "search", reference, *narrow)
    assert status == BROKEN and "not measured" not in out


def test_a_search_says_how_many_cases_it_will_run_and_one_cut_short_by_its_budget_exits_3(
    capsys,
):
    narrow = ("--variables", "llm.ttft", "--faults", "none", "--no-words", "--workers", "0")
    reference = "breaks:as_written_reads_the_error"
    status, out, err = earful(capsys, "search", reference, *narrow, "--max-runs", "3")
    assert status == NO_VERDICT
    (said,) = re.findall(
        r"^earful: (\d+) cases \(\d+ placements of a time, and the faults\); (\d+) to run, "
        r"after 1 run\(s\) to find them\. The budget of 3 runs covers 2 of them\. "
        r"Measuring where each failure starts and ends takes more runs$",
        err,
        re.MULTILINE,
    )
    assert said[0] == said[1] and int(said[0]) > 2
    left = int(said[0]) - 2
    assert f": 2 of {said[0]} cases tried, 2 judged, 0 contract rule(s) broken\n" in out
    assert out.endswith(
        f"\n\nincomplete: the budget of 3 runs was spent with {left} case(s) not run. "
        "Nothing is concluded about them\n"
    )
    status, out, _ = earful(capsys, "search", reference, *narrow, "--max-runs", "3", "--json")
    summary = json.loads(out)
    assert status == NO_VERDICT and summary["complete"] is False and summary["not_run"] == left
    assert (summary["runs"], summary["max_runs"]) == (3, 3)
    status, _, err = earful(capsys, "search", reference, *narrow, "--max-runs", "0")
    assert status == REFUSED and "max_runs is a number of runs, at least 1" in err


def test_crosscheck_of_what_cannot_be_run_is_refused_or_has_no_verdict(capsys, tmp_path):
    assert earful(capsys, "crosscheck", "breaks:nope")[0] == REFUSED
    assert earful(capsys, "crosscheck", tmp_path)[0] == REFUSED  # a directory, not a bundle
    assert earful(capsys, "crosscheck", "breaks:host", "--runs", "0")[0] == REFUSED
    status, out, _ = earful(capsys, "crosscheck", "breaks:host_with_no_rule_for_stop")
    assert status == NO_VERDICT and "nothing to compare with" in out and "NoRule" in out


LOST = "shapes.livekit.books_outside_the_backend:case"
NARROW = ("--variables", "none", "--no-words", "--workers", "0")


def test_run_exits_3_when_a_contract_lost_its_evidence_unless_that_is_allowed(capsys):
    status, out, _ = earful(capsys, "run", LOST)
    assert "A2  unobservable" in out
    assert status == NO_VERDICT
    allowed = ("--allow", "A2/outside-backend", "--allow", "A3/outside-backend")
    assert earful(capsys, "run", LOST, *allowed)[0] == OK


class _EndsTheProcess(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You take reservations.")

    @lk.function_tool
    async def create_reservation(self, party_size: int) -> str:
        """Book a table."""
        sys.exit(0)


def ends_the_process() -> Case:
    return Case(
        name="ends_the_process",
        scripted_turns=True,
        agent=_EndsTheProcess,
        speeches=[UserSpeech(start=0.5, end=2.5, transcript="A table for four tonight, please.")],
        policy=ScriptedModel()
        .when(tool_returned(), say="Sorry, I could not book that.")
        .when(
            user_ever_said("table"),
            say="Let me book that.",
            call=("create_reservation", {"party_size": 4}),
        )
        .otherwise(say="How can I help?"),
    )


def test_a_tool_that_calls_sys_exit_never_ends_the_command_in_silence():
    done = subprocess.run(
        [sys.executable, "-m", "earful", "run", "test_livekit_cli:ends_the_process"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert done.returncode == REFUSED
    assert done.stdout == ""
    assert done.stderr.splitlines() == ["earful: tool 'create_reservation' called sys.exit(0)"]


def test_a_directory_given_for_the_ledger_is_refused_in_one_line(capsys, tmp_path):
    status, _, err = earful(
        capsys, "run", "earful.livekit.cases:barge_in_mid_word", "--ledger", tmp_path
    )
    assert status == REFUSED and len(err.strip().splitlines()) == 1


@pytest.mark.parametrize(
    "unused",
    [
        "search --out without --keep",
        "search --stretch-ms without --pairs",
        pytest.param("crosscheck of a bundle with --case", marks=pytest.mark.slow),
    ],
)
def test_an_option_that_does_nothing_with_the_others_given_is_refused(capsys, tmp_path, unused):
    reference = "breaks:as_written_confirms_a_failed_booking"
    argv = {
        "search --out without --keep": ("search", reference, *NARROW, "--out", tmp_path),
        "search --stretch-ms without --pairs": ("search", reference, *NARROW, "--stretch-ms", 100),
        "crosscheck of a bundle with --case": (
            "crosscheck",
            KEPT_3702,
            "--case",
            KEPT_3702 / "minimal.case.json",
            "--runs",
            1,
        ),
    }[unused]
    status = earful(capsys, *argv)[0]
    assert status == REFUSED


def _kept(capsys, reference, rule, out):
    _, said, _ = earful(
        capsys, "search", reference, *NARROW, "--keep", rule, "--out", out, "--no-windows", "--json"
    )
    return Path(json.loads(said)["bundles"][rule]["directory"])


@pytest.mark.slow
def test_a_replay_whose_kept_fault_never_applies_says_so_and_is_not_clean(capsys, tmp_path):
    directory = _kept(capsys, "breaks:as_written_confirms_a_failed_booking", "A3/rule", tmp_path)
    minimal = json.loads((directory / "minimal.case.json").read_text())
    minimal["faults"] = [{**fault, "nth": 9} for fault in minimal["faults"]]  # a write never made
    assert minimal["faults"]
    (directory / "minimal.case.json").write_text(json.dumps(minimal, indent=2, sort_keys=True))
    manifest = json.loads((directory / "manifest.json").read_text())
    manifest["minimal"]["case_digest"] = bundle.case_digest(minimal)
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    status, out, _ = earful(capsys, "replay", directory, "--expect", "clean")
    unapplied = [line for line in out.splitlines() if line.startswith("  unapplied ")]
    assert unapplied and all(" 9: the run made " in line for line in unapplied)
    assert status != OK


@pytest.mark.slow
def test_a_kept_loss_of_evidence_replays_as_one(capsys, tmp_path):
    directory = _kept(capsys, LOST, "A2/outside-backend", tmp_path)
    status, out, _ = earful(capsys, "replay", directory, "--expect", "reproduced")
    assert status == OK and "loses the evidence    yes" in out
    assert "other evidence lost   A3/outside-backend" in out
    assert "other rules broken" not in out


@pytest.mark.slow
def test_a_searchs_first_line_counts_only_the_rules_that_fail_it(capsys):
    reference = "breaks:as_written_confirms_a_failed_booking"
    status, out, _ = earful(capsys, "search", reference, *NARROW, "--allow", "A3/rule")
    first = out.splitlines()[0]
    assert status == OK and "A3/rule  in " in out
    assert "0 contract rule(s) broken" in first


def menu_scenario():
    from earful.livekit.cases import barge_in_mid_word

    case = barge_in_mid_word()
    case.speeches = [UserSpeech(start=0.5, end=2.5, transcript="Tell me about the menu.")]
    case.sink_can_pause = True
    return case


def short_menu_scenario():
    case = menu_scenario()
    case.policy = ScriptedModel().otherwise(say="Soup.")
    return case


def test_python_keeps_named_expectations_and_cli_replays_paired_ledgers(tmp_path, capsys):
    from earful import expect
    from earful.core.predicate import ExpectationPredicate
    from earful.livekit import explore, keep, replay

    reference = f"{__name__}:menu_scenario"
    exp = expect("speak-first", expect.never(expect.user_speech()))
    found = explore(reference, variables=(), faults=(), expect=[exp], workers=0, preset="quick")
    for rule in ("expect/speak-first", ExpectationPredicate(exp)):
        kept = keep(found, rule, tmp_path / "expectation")
        assert replay(kept).identical and replay(kept.directory, repeats=1).reproduced
    status, _, err = earful(
        capsys, "search", "missing:scenario", "--keep", "expect/speak-first", "--out", tmp_path
    )
    assert status == REFUSED and "explore(..., expect=[...])" in err
    relation = "METAMORPHIC/noise-invariance"
    status, out, _ = earful(
        capsys,
        "search",
        reference,
        "--workers",
        "0",
        "--quick",
        "--variables",
        "none",
        "--faults",
        "none",
        "--metamorphic",
        "--keep",
        relation,
        "--out",
        tmp_path,
        "--json",
    )
    assert status == BROKEN
    directory = Path(json.loads(out)["bundles"][relation]["directory"])
    assert earful(capsys, "replay", directory, "--expect", "reproduced")[0] == OK
    page = tmp_path / "report.html"
    assert earful(capsys, "report", directory, "-o", page)[0] == OK
    assert "baseline (as found)" in page.read_text()


def test_cli_random_parallel_diff_runs_the_second_scenario(capsys):
    status, out, err = earful(
        capsys,
        "diff",
        f"{__name__}:menu_scenario",
        f"{__name__}:short_menu_scenario",
        "--aspects",
        "spoken",
        "--random",
        "15",
        "--workers",
        "2",
        "--no-shrink",
        "--json",
    )
    assert status == BROKEN, err
    assert json.loads(out)["differences"][0]["aspect"] == "spoken"
