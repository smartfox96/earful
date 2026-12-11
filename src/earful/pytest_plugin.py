"""The pytest plugin: the ``earful`` fixture, and the evidence of a failing test.
Pytest loads it wherever Earful is installed, so the adapter is imported only when used."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
from collections.abc import Callable, Generator, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from . import _adapters
from .core import bundle, html
from .core.checker.labels import labeled
from .core.ledger import write_jsonl

if TYPE_CHECKING:
    from .core.crosscheck import CrossCheck, Tolerance
    from .core.diff import DiffResult
    from .core.metamorphic import MetamorphicReport
    from .core.predicate import Predicate
    from .core.search import Exploration, Plan
    from .core.temporal import Expectation
    from .livekit import Case as LiveKitCase
    from .livekit import RunResult as LiveKitResult
    from .livekit import Scenario as LiveKitScenario
    from .pipecat import Case as PipecatCase
    from .pipecat import RunResult as PipecatResult
    from .pipecat import Scenario as PipecatScenario

    Source = (
        str
        | LiveKitCase
        | PipecatCase
        | Callable[[], LiveKitCase | PipecatCase]
        | LiveKitScenario
        | PipecatScenario
    )

_KEY = pytest.StashKey["Earful"]()


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("earful", "voice-agent regression tests")
    group.addoption(
        "--earful-out",
        default=".earful",
        metavar="DIR",
        help="where the ledgers and cases of failing tests are written (default: .earful)",
    )
    group.addoption(
        "--earful-workers",
        type=_workers,
        default=None,
        metavar="N",
        help="worker processes for a search that does not say how many; 0 runs it in "
        "the test's process (default: auto, one per processor for a scenario that can "
        "be imported, and the test's process otherwise)",
    )

    group.addoption(
        "--earful-preset",
        choices=("standard", "quick", "thorough"),
        default=None,
        help="default search preset",
    )


def _workers(text: str) -> int | None:
    if text == "auto":
        return None
    try:
        workers = int(text)
    except ValueError:
        workers = -1
    if workers < 0:
        raise pytest.UsageError(f"--earful-workers takes a number of processes or auto; got {text}")
    return workers


class Earful:
    """What a test is given as ``earful``. It remembers what the test ran."""

    def __init__(
        self,
        directory: Path,
        workers: int | None,
        *,
        spread: bool = False,
        preset: str | None = None,
    ) -> None:
        self.directory = directory  # where this test's evidence goes if it fails
        self.workers = workers  # None: as many as suits each search
        self.preset = preset
        self.spread = spread  # this test run already uses the processors (pytest-xdist)
        self.runs: list[LiveKitResult | PipecatResult] = []
        self.searches: list[Exploration] = []
        self.metamorphics: list[
            tuple[str, LiveKitScenario | PipecatScenario, MetamorphicReport]
        ] = []
        self.diffs: list[
            tuple[LiveKitScenario | PipecatScenario, LiveKitScenario | PipecatScenario, DiffResult]
        ] = []

    def run(
        self, scenario: Source, *, data: dict[str, Any] | None = None, seed: int | None = None
    ) -> LiveKitResult | PipecatResult:
        """Run a scenario with its framework adapter."""
        adapter, source = _adapters.select(scenario)

        try:
            result = adapter.run(source, data=data, seed=seed)
        except adapter.InvalidRun as exc:
            self.runs.append(exc.result)
            raise
        self.runs.append(result)
        return result

    def explore(
        self,
        scenario: Source,
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        workers: int | None = None,
        variables: Iterable[str] | None = None,
        faults: Iterable[str] | None = None,
        fault_profile: str | None = None,
        pairs: bool = False,
        profiles: int = 0,
        random: int = 0,
        speeches: Iterable[int] | None = None,
        moments: Iterable[str] | None = None,
        words: bool = True,
        max_runs: int | None = None,
        planned: Callable[[Plan], None] | None = None,
        delay_limit_us: int | None = None,
        wait_us: int | None = None,
        stretch_us: int | None = None,
        expect: Sequence[Expectation] = (),
        metamorphic: bool | Iterable[str] = False,
        preset: str | None = None,
    ) -> Exploration:
        """Search a scenario with the adapter's ``explore``; what is left out is its default.
        Where neither ``workers`` nor the command line says how many, the adapter chooses,
        unless pytest-xdist spread the test run, which searches in-process."""
        adapter, source = _adapters.select(scenario)
        options: dict[str, Any] = {
            "data": data,
            "seed": seed,
            "pairs": pairs,
            "profiles": profiles,
            "random": random,
            "fault_profile": fault_profile,
            "expect": expect,
            "metamorphic": metamorphic,
            "speeches": speeches,
            "moments": moments,
            "words": words,
            "max_runs": max_runs,
            "planned": planned,
        }
        given = {
            "preset": preset if preset is not None else self.preset,
            "variables": variables,
            "faults": faults,
            "delay_limit_us": delay_limit_us,
            "wait_us": wait_us,
            "stretch_us": stretch_us,
        }
        options.update({name: value for name, value in given.items() if value is not None})
        workers = self._search_workers(workers)
        found = adapter.explore(source, workers=workers, **options)
        self.searches.append(found)
        return found

    def record(
        self,
        scenario: Source,
        output: Path | str | None = None,
        *,
        model: str = "gpt-4o-mini",
        base_url: str | None = None,
        api_key: str | None = None,
        completer: Any = None,
        claims: Any = None,
        seed: int | None = None,
    ) -> Path:
        """Record the scenario's model replies to a cassette."""
        adapter, source = _adapters.select(scenario)
        return adapter.record(
            source,
            output,
            model=model,
            base_url=base_url,
            api_key=api_key,
            completer=completer,
            claims=claims,
            seed=seed,
        )

    def metamorphic(
        self,
        scenario: Source,
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        relations: Iterable[str] = ("noise-invariance", "retry-idempotency"),
        shrink: bool = True,
        max_runs: int | None = None,
        wait_us: int = 1000000,
    ) -> MetamorphicReport:
        """Check the scenario's behavior under each requested transformation."""
        adapter, source = _adapters.select(scenario)
        report = adapter.metamorphic(
            source,
            data=data,
            seed=seed,
            relations=relations,
            shrink=shrink,
            max_runs=max_runs,
            wait_us=wait_us,
        )
        self.metamorphics.append((source.name, source, report))
        return report

    def diff(
        self,
        scenario_a: Source,
        scenario_b: Source,
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        aspects: Sequence[str] = ("effects",),
        variables: Iterable[str] | None = None,
        faults: Iterable[str] | None = (),
        fault_profile: str | None = None,
        max_runs: int | None = None,
        shrink: bool = True,
        random: int = 0,
        workers: int | None = None,
    ) -> DiffResult:
        """Search two scenarios for a difference under identical inputs."""
        adapter_a, a = _adapters.select(scenario_a)
        adapter_b, b = _adapters.select(scenario_b)
        if adapter_a is not adapter_b:
            raise ValueError(
                "in-process diff requires both scenarios to use the same framework adapter"
            )
        workers = self._search_workers(workers)
        options = {"variables": variables} if variables is not None else {}
        result = adapter_a.diff(
            a,
            b,
            data=data,
            seed=seed,
            aspects=aspects,
            faults=faults,
            fault_profile=fault_profile,
            max_runs=max_runs,
            shrink=shrink,
            random=random,
            workers=workers,
            **options,
        )
        self.diffs.append((a, b, result))
        return result

    def cross_check(
        self,
        scenario: Source,
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        runs: int = 3,
        tolerance: Tolerance | None = None,
    ) -> CrossCheck:
        """Compare virtual-clock evidence to runs on the real clock."""
        adapter, source = _adapters.select(scenario)
        return adapter.cross_check(source, data=data, seed=seed, runs=runs, tolerance=tolerance)

    def _search_workers(self, workers: int | None) -> int | None:
        if workers is None:
            workers = self.workers  # what the command line says
        if workers is None and self.spread:
            workers = 0  # pytest-xdist already runs a test on each processor
        return workers

    def keep(
        self,
        found: Exploration,
        rule: Predicate | str,
        directory: Path | str | None = None,
        *,
        repeats: int = 3,
    ) -> bundle.Bundle:
        """Keep a failure as a bundle. The default directory is
        under this test's evidence directory, named after the rule."""
        from .scripted.scenario import importable

        reference = importable(found.case["scenario"], "keep a failure as a bundle")
        adapter, _ = _adapters.select(reference)
        if directory is None:
            directory = self.directory / ("bundle." + _slug(str(rule)))
        return adapter.keep(found, rule, directory, repeats=repeats)

    def replay(self, directory: Path | str, *, repeats: int = 3) -> bundle.Replay:
        """Run a bundle's reduced case with its recorded framework."""
        kept = bundle.load(Path(directory))
        adapter = _adapters.by_framework(kept.manifest["framework"]["name"])
        return adapter.replay(kept, repeats=repeats)

    def evidence(self) -> list[str]:
        """Write what the test ran to its directory and return a line for each file."""
        lines: list[str] = []

        def write(
            name: str, events: list[dict[str, Any]], *, expect: Sequence[Expectation] = ()
        ) -> None:
            ledger, report = (
                self.directory / f"{name}.ledger.jsonl",
                self.directory / f"{name}.html",
            )
            write_jsonl(events, ledger, normalized=True)
            report.write_text(html.render(events, title=name, expect=expect), encoding="utf-8")
            lines.append(f"    ledger  {_shown(ledger)}")
            lines.append(f"    report  {_shown(report)}")

        def save_case(name: str, example: dict[str, Any]) -> None:
            saved = self.directory / f"{name}.case.json"
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_text(json.dumps(example, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            lines.append(f"    case    {_shown(saved)}")

        for number, result in enumerate(self.runs, 1):
            broke = ", ".join(map(labeled, result.report.broken())) or (
                "nothing" if result.report.valid else "not valid evidence"
            )
            line = f"run {number} ({result.case}) breaks {broke}"
            if lost := result.report.lost():
                line += f", lost evidence for {', '.join(map(labeled, lost))}"
            lines.append(line)
            write(f"run-{number}.{_slug(result.case)}", result.events)
        for number, found in enumerate(self.searches, 1):
            header = (found.runner.ledger(found.case) or [{}])[0].get("data", {})
            case = header.get("case", "case")
            for one in found.breaks():
                name = f"search-{number}.{_slug(case)}.{_slug(str(one.predicate))}"
                lines.append(
                    f"search {number} ({case}) breaks {labeled(one.predicate)}: {one.what}"
                )
                save_case(name, one.example)
                ledger = found.runner.ledger(one.example)
                if ledger is not None:
                    write(name, ledger, expect=found.runner.expect)
        for number, (reference, scenario, report) in enumerate(self.metamorphics, 1):
            for finding in report.failures:
                example = finding.minimal or finding.case
                if example is not None:
                    events = scenario.run(example)
                    case = events[0]["data"].get("case", reference)
                    name = f"metamorphic-{number}.{_slug(case)}.{_slug(finding.relation)}"
                    relation = labeled(f"METAMORPHIC/{finding.relation}")
                    lines.append(f"metamorphic {number} ({case}) breaks {relation}")
                    save_case(name, example)
                    write(name, events)
        for number, (a, b, compared) in enumerate(self.diffs, 1):
            example = compared.minimal_case or compared.found_case
            if compared.diverged and example is not None:
                name = f"diff-{number}"
                lines.append(f"diff {number} diverged on {', '.join(compared.aspects)}")
                save_case(name, example)
                write(name + ".a", a.run(example))
                write(name + ".b", b.run({**example, "scenario": b.name}))
        return lines


def _shown(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-") or "unnamed"


@pytest.fixture
def earful(request: pytest.FixtureRequest) -> Earful:
    """Runs and searches voice-agent scenarios, and keeps the evidence if the test fails."""
    config = request.config
    out = Path(config.getoption("--earful-out"))
    if not out.is_absolute():
        out = config.rootpath / out
    nodeid = request.node.nodeid
    name = _slug(nodeid)
    if len(name) > 180 or not re.fullmatch(r"[a-z_0-9]+\.py::[a-z_0-9]+", nodeid):
        digest = hashlib.sha256(nodeid.encode()).hexdigest()[:20]
        name = f"{name[:180]}-{digest}"
    directory = out / name
    # What an earlier run of this test left is not evidence of this one.
    shutil.rmtree(directory, ignore_errors=True)
    with contextlib.suppress(OSError):
        out.rmdir()  # only if nothing else is in it
    helper = Earful(
        directory,
        config.getoption("--earful-workers"),
        preset=config.getoption("--earful-preset"),
        spread=hasattr(config, "workerinput"),  # set in a worker process of pytest-xdist
    )
    request.node.stash[_KEY] = helper
    return helper


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, Any, None]:
    outcome = yield
    report = outcome.get_result()
    helper = item.stash.get(_KEY, None)
    if helper is None or report.when != "call" or not report.failed:
        return
    try:
        lines = helper.evidence()
    except Exception as exc:  # noqa: BLE001 - never turn a failing test into a crash
        lines = [f"the evidence could not be written: {type(exc).__name__}: {exc}"]
    if lines:
        report.sections.append(("earful", "\n".join(lines)))


__all__ = ["Earful", "earful"]
