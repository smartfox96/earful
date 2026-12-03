"""Pipecat's tool-result liveness regression and its passing control."""

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("pipecat")

from earful.core.checker import FAIL, PASS
from earful.pipecat import run
from earful.pipecat.cases import cough_during_tool_call, realtime_book_then_interrupt

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@pytest.mark.parametrize("cancel", [True, False])
def test_cough_during_tool_call_commits_without_an_audible_reply(cancel):
    result = run(cough_during_tool_call(cancel_on_interruption=cancel))
    assert result.report.outcome("L1") == FAIL
    (late,) = result.report.results["L1"].failures
    assert [finding.rule for finding in late.findings] == ["milestone 3"]
    assert result.report.outcome("A2") == PASS
    assert result.report.results["A2"].verdicts[0].measures["committed"] == 1
    kinds = [event["kind"] for event in result.events]
    assert kinds.count("llm.request") == 1 and "playout.started" not in kinds
    assert ("tool.cancelled" in kinds) is cancel
    assert ("tool.returned" in kinds) is not cancel


def test_the_reservation_is_confirmed_without_the_cough():
    case = cough_during_tool_call()
    case.speeches = case.speeches[:1]
    result = run(case)
    result.assert_contracts(require=("L1", "A2", "A3"))
    kinds = [event["kind"] for event in result.events]
    assert kinds.count("llm.request") == 2
    assert kinds.count("effect.committed") == kinds.count("playout.started") == 1


@pytest.mark.slow
def test_the_5823_script_rejects_a_release_that_should_have_the_fix(tmp_path):
    script = SCRIPTS / "spike_5823.py"
    wrong = tmp_path / "wrong.py"
    original = "FIXED_IN: tuple[int, int, int] | None = None"
    source = script.read_text()
    assert original in source
    wrong.write_text(source.replace(original, original.replace("= None", "= (0, 0, 0)")))

    def execute(path):
        return subprocess.run(
            [sys.executable, str(path)], capture_output=True, text=True, check=False
        )

    control = execute(script)
    assert control.returncode == 0, control.stderr
    assert '"distinct_hashes": 1' in control.stdout
    mutated = execute(wrong)
    assert mutated.returncode == 1
    assert any(line.startswith("#5823: L1 is fail") for line in mutated.stderr.splitlines())


def test_6569_conversation_retains_the_realtime_tool_result_on_pipecat():
    case = realtime_book_then_interrupt()
    result = run(case)
    result.assert_contracts(require=("A2", "A3", "M1", "M2", "L1", "L2"))
    kinds = [event["kind"] for event in result.events]
    assert kinds.count("effect.committed") == kinds.count("realtime.truncated") == 1

    case.speeches = case.speeches[:1]
    control = run(case)
    control.assert_contracts(require=("A2", "A3", "M2", "L1"))
    assert sum(e["kind"] == "effect.committed" for e in control.events) == 1
    assert all(e["kind"] != "realtime.truncated" for e in control.events)
