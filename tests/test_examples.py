"""The README's booking example fails as shipped and passes with the README's fix."""

import re
import shutil
from pathlib import Path

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

import earful.livekit  # noqa: F401 - before pytest is run on a project; see test_livekit_pytest_plugin

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "booking"
AS_SHIPPED = "await self._reservations.create(party_size)"
FIXED = 'await self._reservations.create(party_size, idempotency_key=f"table-for-{party_size}")'

VERSION = tuple(int(part) for part in lk.__version__.split(".")[:3])
QUICKSTART_RELEASE = (1, 8, 13)  # the release scripts/quickstart_check.sh installs

pytestmark = pytest.mark.slow


@pytest.fixture
def example(pytester):
    for name in ("agent.py", "test_booking.py"):
        shutil.copy(EXAMPLE / name, pytester.path / name)
    return pytester


def run(example):
    return example.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:asyncio")


def test_as_shipped_the_conversation_passes_and_the_search_finds_a_second_booking(example):
    result = run(example)
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(
        [
            "*ContractFailure: booking on livekit-agents *contract rule(s) broken*",
            "*A2/rule  in *  — Duplicate side effect",
            "*2 durable effects for 'book-table'; the scenario authorized 1*",
            "*changed: backend.timeout 1*",
            "search 1 (booking) breaks A2/rule (Duplicate side effect): backend.timeout 1*",
        ]
    )
    kept = example.path / ".earful" / "test_booking.py-test_every_timing_and_fault_near_it"
    assert (kept / "search-1.booking.A2-rule.case.json").exists()
    assert (kept / "search-1.booking.A2-rule.ledger.jsonl").exists()


SKILL = EXAMPLE.parents[1] / "skills" / "earful" / "SKILL.md"
# An agent with the tool the skill's test names.
SUPPORT_AGENT = '''
import livekit.agents as lk


class SupportAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You handle refunds.")

    @lk.function_tool
    async def issue_refund(self, order: str) -> str:
        """Refund an order.

        Args:
            order: The order number
        """
        raise AssertionError("a test reached the payment service")
'''


def test_the_test_the_skill_shows_a_coding_assistant_runs_as_written(pytester, monkeypatch):
    """The skill's search is green on the release used in the walkthrough."""
    import sys

    for module in ("myapp", "myapp.agent"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    (shown, *_others) = re.findall(r"```python\n(.*?)```", SKILL.read_text(), flags=re.DOTALL)
    (pytester.path / "myapp").mkdir()
    (pytester.path / "myapp" / "__init__.py").write_text("")
    (pytester.path / "myapp" / "agent.py").write_text(SUPPORT_AGENT)
    (pytester.path / "test_refund.py").write_text(shown)
    if VERSION == QUICKSTART_RELEASE:
        run(pytester).assert_outcomes(passed=2)
    else:
        result = pytester.runpytest_inprocess(
            "-p", "no:cacheprovider", "-p", "no:asyncio", "-k", "as_written"
        )
        result.assert_outcomes(passed=1, deselected=1)


def test_with_an_idempotency_key_sent_the_second_booking_is_gone(example):
    """The fix removes A2/rule on every release. The whole search is asserted to pass only
    from the release the quickstart is written against."""
    agent = example.path / "agent.py"
    source = agent.read_text()
    assert source.count(AS_SHIPPED) == 1
    agent.write_text(source.replace(AS_SHIPPED, FIXED))
    result = run(example)
    assert "A2/rule" not in result.stdout.str()
    if VERSION >= QUICKSTART_RELEASE:
        result.assert_outcomes(passed=2)
        assert not (example.path / ".earful").exists()


def test_the_qa_example_runs_the_conversation_and_search(pytester):
    qa = EXAMPLE.with_name("qa")
    for name in ("agent.py", "test_qa.py"):
        shutil.copy(qa / name, pytester.path / name)
    run(pytester).assert_outcomes(passed=2)


def test_the_worker_example_runs_its_entrypoint_and_search(pytester):
    """The conversation passes on every release. Before 1.8.12 the search finds what the
    release leaves out of the model's context when the caller hangs up (M2)."""
    worker = EXAMPLE.with_name("worker")
    for name in ("worker.py", "test_worker.py"):
        shutil.copy(worker / name, pytester.path / name)
    result = run(pytester)
    if VERSION >= (1, 8, 12):
        result.assert_outcomes(passed=2)
    else:
        result.assert_outcomes(passed=1, failed=1)
        said = result.stdout.str()
        assert set(re.findall(r"^E\s+([ALM]\d)/rule \w  in ", said, re.MULTILINE)) == {"M2"}, said
        assert "changed: user.hangup 0" in said
