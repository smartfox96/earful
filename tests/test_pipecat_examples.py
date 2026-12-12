"""The Pipecat booking example fails as shipped and passes as its walkthrough ends."""

from __future__ import annotations

import re
import shutil
import sys
import types
from importlib.metadata import version
from pathlib import Path

import pytest

pytest.importorskip("pipecat")


import earful.pipecat  # noqa: F401 - before pytest is run on a project, as in test_examples

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "pipecat_booking"
PAGE = (ROOT / "docs" / "pipecat.md").read_text()
AS_SHIPPED = "await reservations.create(party_size)"
FIXED = 'await reservations.create(party_size, idempotency_key=f"table-for-{party_size}")'
SEARCHED = "earful.explore(booking).assert_contracts()"
ALLOWED = (
    "earful.explore(booking).assert_contracts(\n"
    '        allow=["M2/rule d", "M1/rule 2", "M1/rule 4", "M1/rule 5"],\n'
    "    )"
)

pytestmark = pytest.mark.slow


@pytest.fixture
def example(pytester):
    for name in ("bot.py", "test_booking.py"):
        shutil.copy(EXAMPLE / name, pytester.path / name)
    return pytester


def run(example):
    return example.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:asyncio")


def _change(path, old, new):
    source = path.read_text()
    assert source.count(old) == 1
    path.write_text(source.replace(old, new))


def _forgets_a_slow_reply():
    """Pipecat 1.16 and 1.17 forget a reply whose voice takes over 3 s to start (M1 rule 2)."""
    return tuple(int(part) for part in version("pipecat-ai").split(".")[:2]) < (1, 18)


def test_pipecat_as_shipped_the_conversation_passes_and_the_search_finds_a_second_booking(example):
    result = run(example)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*ContractFailure: booking on pipecat-ai *contract rule(s) broken*",
            "*A2/rule  in *  — Duplicate side effect",
            "*2 durable effects for 'book-table'; the scenario authorized 1*",
            "search 1 (booking) breaks A2/rule (Duplicate side effect): backend.timeout 1*",
        ]
    )
    kept = example.path / ".earful" / "test_booking.py-test_every_timing_and_fault_near_it"
    assert (kept / "search-1.booking.A2-rule.case.json").exists()
    # Each supported release prints its own installed version in the quoted report.
    (quoted,) = [
        block
        for block in re.findall(r"```text\n(.*?)```", PAGE, flags=re.DOTALL)
        if "ContractFailure" in block
    ]
    quoted = quoted.replace("pipecat-ai 1.18.0", f"pipecat-ai {version('pipecat-ai')}")
    said = result.stdout.str()
    forgets = _forgets_a_slow_reply()
    for line in filter(None, (line.strip() for line in quoted.splitlines())):
        if "run(s):" in line:
            assert "6 to find where to put things, 1098 for the cases" in said, said
            assert forgets or "113 to measure the failures" in said, said
            continue
        if forgets and line.startswith(("ContractFailure", "M1 ")):
            continue  # on 1.16 and 1.17 these also count M1 rule 2
        assert line in said, line
    if forgets:
        result.stdout.fnmatch_lines(
            [
                "*: 1102 cases tried, 1102 judged, 4 contract rule(s) broken",
                "*M1/rule 2  in 5 case(s)  — Heard speech missing from memory",
                "*call 2: all 6 word(s) were played to the end and none is remembered",
                "*breaks with tts.ttfb 1 from 3.001 s *",
            ]
        )


def test_pipecat_with_a_key_sent_the_second_booking_is_gone_and_the_page_ends_green(example):
    """The walkthrough's two steps: send the key, then allow what a hangup leaves behind."""
    _change(example.path / "bot.py", AS_SHIPPED, FIXED)
    result = run(example)
    result.assert_outcomes(passed=1, failed=1)
    said = result.stdout.str()
    assert "A2/rule" not in said
    found = {"M2/rule d", "M1/rule 4", "M1/rule 5"}
    if _forgets_a_slow_reply():
        found.add("M1/rule 2")
    assert set(re.findall(r"^E\s+([ALM]\d/rule(?: \w)?)  in ", said, re.MULTILINE)) == found
    _change(example.path / "test_booking.py", SEARCHED, ALLOWED)
    run(example).assert_outcomes(passed=2)


def test_pipecat_the_page_shows_the_example_and_its_two_changes_as_they_are():
    shown = re.findall(r"```python\n(.*?)```", PAGE, flags=re.DOTALL)
    for name in ("bot.py", "test_booking.py"):
        assert (EXAMPLE / name).read_text() in shown, name
    assert f"confirmation = {FIXED}" in PAGE and ALLOWED in PAGE
    assert f"confirmation = {AS_SHIPPED}\n" in (EXAMPLE / "bot.py").read_text()
    assert SEARCHED in (EXAMPLE / "test_booking.py").read_text()


def _registers_its_functions(llm, reservations):
    """The application's set-up the skill's example imports from mybot.bot."""

    async def create_reservation(params):
        receipt = await reservations.create(params.arguments["party_size"])
        await params.result_callback(f"Booked: {receipt}.")

    llm.register_function("create_reservation", create_reservation)


def test_the_skills_pipecat_example_passes_its_own_two_tests(monkeypatch):
    from earful.pytest_plugin import Earful

    skill = (ROOT / "skills" / "earful" / "SKILL.md").read_text()
    section = skill.split("## A Pipecat bot", 1)[1]
    (block,) = re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)[:1]
    bot = types.ModuleType("mybot.bot")
    bot.register_functions = _registers_its_functions
    monkeypatch.setitem(sys.modules, "mybot", types.ModuleType("mybot"))
    monkeypatch.setitem(sys.modules, "mybot.bot", bot)
    names: dict = {}
    exec(compile(block, "SKILL.md", "exec"), names)  # noqa: S102
    fixture = Earful(Path.cwd(), workers=0)
    names["test_as_written"](fixture)
    names["test_every_timing_and_fault_near_it"](fixture)


def test_each_pipecat_case_page_runs_its_commands_on_the_named_release(monkeypatch, capsys):
    from doc_examples import commands

    from earful.cli import BROKEN, NO_VERDICT, OK, main

    monkeypatch.chdir(ROOT)
    installed = version("pipecat-ai")
    executable = f".venvs/pc-{installed}/bin/earful"
    ran = set()
    for page in (ROOT / "docs" / "cases").glob("*.md"):
        for program, command, *arguments in commands(str(page)):
            if program != executable:
                continue
            ran.add(command)
            status = main([command, *arguments])
            output = capsys.readouterr().out
            if command == "crosscheck":
                assert "of 3 real-clock runs agree" in output, output
                # A busy host can deliver monotonic timers too late for audio playout.
                unusable = re.findall(
                    r"^run \d: cannot be compared\n((?:    .*\n?)+)", output, re.MULTILINE
                )
                reasons = [line.strip() for reason in unusable for line in reason.splitlines()]
                assert status in ((NO_VERDICT,) if unusable else (OK, BROKEN)), output
                assert all(
                    reason.startswith("playout ran ahead of its audio") for reason in reasons
                )
            else:
                assert status == (BROKEN if command == "check" else OK), output
    if installed in {"1.16.0", "1.17.0", "1.18.0"}:
        assert {"replay", "crosscheck"} <= ran


def test_the_pipecat_qa_example_runs_the_conversation_and_search(pytester):
    qa = EXAMPLE.with_name("pipecat_qa")
    for name in ("bot.py", "test_qa.py"):
        shutil.copy(qa / name, pytester.path / name)
    run(pytester).assert_outcomes(passed=2)
