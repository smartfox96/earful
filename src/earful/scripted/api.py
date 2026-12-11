"""What a test calls: run a scenario, search it, keep a failure, replay one."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import warnings
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures.process import BrokenProcessPool
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType
from typing import Any, Generic, ParamSpec, Protocol, TypeVar

from ..core import bundle, crosscheck, diff, metamorphic, search
from ..core.predicate import Predicate
from ..core.search.random_search import check_samples
from ..core.shrink import nearest
from ..core.temporal import Expectation
from .case import Case as ScriptedCase
from .case import WorkersUnavailable
from .cassette import Claims
from .kernel.run import REAL_CLOCK_TIMEOUT
from .model import Reply
from .scenario import ScenarioBase, isolated_runner, same_scenario, seeded
from .turns import record_case, turn_cache
from .world import Turn

# Named as an adapter names its own classes: help() prints these names.
Case = TypeVar("Case")
RunResult = TypeVar("RunResult", bound="Result")
CaseT_contra = TypeVar("CaseT_contra", contravariant=True)
ResultT_co = TypeVar("ResultT_co", covariant=True)
P = ParamSpec("P")
R = TypeVar("R")


class Result(Protocol):
    @property
    def events(self) -> list[dict[str, Any]]: ...


class RunCase(Protocol[CaseT_contra, ResultT_co]):
    def __call__(
        self, case: CaseT_contra, seed: int = 0, *, virtual: bool = True, require_valid: bool = True
    ) -> ResultT_co: ...


def _run_for_scenario(fn: search.Run, ref: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    return fn({**data, "scenario": ref})


def function(method: Callable[P, R], module: str) -> Callable[P, R]:
    """A bound method as a function of ``module``, which is how ``help()`` then shows it."""

    @functools.wraps(method)
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        return method(*args, **kwargs)

    call.__module__ = module
    call.__qualname__ = call.__name__
    return call


class AdapterAPI(Generic[Case, RunResult]):
    """Run, search and replay with one adapter's case builder and runner."""

    def __init__(
        self,
        scenario: ModuleType,
        run_case: RunCase[Case, RunResult],
        run_in_worker: Callable[[dict[str, Any]], list[dict[str, Any]]],
        quiet: Callable[[], AbstractContextManager[Any]] = contextlib.nullcontext,
    ) -> None:
        self.scenario, self._default_run = scenario, getattr(scenario, "run", None)
        self.run_case, self.run_in_worker, self.quiet = run_case, run_in_worker, quiet

    def _isolated(self, reference: str | None) -> search.Run | None:
        if (
            search.default_workers() == 0
            or getattr(self.scenario, "run", None) is not self._default_run
        ):
            return None
        return isolated_runner(reference, self.run_in_worker, self.scenario.run)

    def run(
        self,
        source: str | Case | Callable[[], Case] | ScenarioBase[Any],
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
    ) -> RunResult:
        """Run a scenario once and return its ledger, with the verdicts on ``report``.
        ``data`` is a case as data (earful.case/1), such as one a search found, and holds its
        own seed. Warns of a declared delay or fault the run never reached. Raises
        ``InvalidRun`` if the run is not valid evidence, ``ValueError`` if either is refused."""
        found = self.scenario.Scenario.of(source)
        same_scenario(found.reference, data)
        with self.quiet():
            if data is None:
                result = self.run_case(found.make(), seed=seeded(None, seed))
            else:
                result = self.run_case(found.build(data), seed=seeded(data, seed))
        unused = result.events[-1]["data"].get("unapplied", [])
        if unused:
            warnings.warn(f"declared but never applied: {'; '.join(unused)}", stacklevel=2)
        return result

    def record(
        self,
        source: str | Case | Callable[[], Case] | ScenarioBase[Any],
        output: Path | str | None = None,
        *,
        model: str = "gpt-4o-mini",
        base_url: str | None = None,
        api_key: str | None = None,
        completer: Callable[..., Reply] | None = None,
        claims: Claims | None = None,
        seed: int | None = None,
    ) -> Path:
        """Run with a live Chat Completions model or custom completer and save its replies."""
        case = self.scenario.Scenario.of(source).make()
        with self.quiet():
            return record_case(
                case,
                self.run_case,
                seeded(None, seed),
                output,
                model,
                base_url,
                api_key,
                completer,
                claims,
            )

    def explore(
        self,
        source: str | Case | Callable[[], Case] | ScenarioBase[Any],
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        workers: int | None = None,
        variables: Iterable[str] = search.DEFAULT_VARIABLES,
        faults: Iterable[str] | None = None,
        fault_profile: str | None = None,
        pairs: bool = False,
        profiles: int = 0,
        random: int = 0,
        speeches: Iterable[int] | None = None,
        moments: Iterable[str] | None = None,
        words: bool = True,
        max_runs: int | None = None,
        planned: Callable[[search.Plan], None] | None = None,
        delay_limit_us: int = search.DELAY_LIMIT_US,
        wait_us: int = search.WAIT_US,
        stretch_us: int = search.STRETCH_US,
        expect: Sequence[Expectation] = (),
        metamorphic: bool | Iterable[str] = False,
        preset: str | None = None,
    ) -> search.Exploration:
        """Search a scenario for the timings and faults at which it breaks a contract.
        ``workers`` above 0 runs cases in that many processes and needs an importable scenario;
        0 runs them in this process. Left out, an importable scenario gets one per processor,
        or this process where workers cannot start.
        ``max_runs`` stops the search at that many runs, with a result that is not ``complete``.
        ``planned`` is told how many cases are about to run.
        Raises ``ValueError`` for a bad argument, ``WorkersUnavailable`` if workers cannot run."""
        found = self.scenario.Scenario.of(source)
        if workers is None:
            passed: dict[str, Any] = {
                "data": data,
                "seed": seed,
                "variables": variables,
                "faults": faults,
                "fault_profile": fault_profile,
                "pairs": pairs,
                "profiles": profiles,
                "random": random,
                "speeches": speeches,
                "moments": moments,
                "words": words,
                "preset": preset,
                "max_runs": max_runs,
                "planned": planned,
                "delay_limit_us": delay_limit_us,
                "wait_us": wait_us,
                "stretch_us": stretch_us,
                "expect": expect,
                "metamorphic": metamorphic,
            }
            auto = self._suited(found.reference)
            if auto:
                with contextlib.suppress(WorkersUnavailable):
                    return self.explore(source, workers=auto, **passed)
                return self.explore(source, workers=0, **passed)
            result = self.explore(source, workers=0, **passed)
            if (isolated := self._isolated(found.reference)) is not None:
                search.confirm_failures(result, isolated)
            return result
        if workers < 0:
            raise ValueError(f"workers is a number of processes, 0 for this one; got {workers}")
        if workers:
            self.scenario.importable(found.reference, "search in worker processes")
        with turn_cache():
            start = found.default(seeded(None, seed)) if data is None else data
        # Checked here too, before any worker process is started.
        variables, resolved_faults = search.check_arguments(
            start, variables, faults, fault_profile=fault_profile, preset=preset
        )
        seeded(data, seed)
        same_scenario(found.reference, data)
        options: dict[str, Any] = {
            "variables": variables,
            "faults": resolved_faults,
            "pairs": pairs,
            "profiles": profiles,
            "random": random,
            "speeches": speeches,
            "moments": moments,
            "words": words,
            "preset": preset,
            "max_runs": max_runs,
            "planned": planned,
            "delay_limit_us": delay_limit_us,
            "wait_us": wait_us,
            "stretch_us": stretch_us,
            "expect": expect,
            "metamorphic": metamorphic,
        }
        if workers == 0:

            def quietly(data: dict[str, Any]) -> list[dict[str, Any]]:
                with self.quiet():
                    return found.run(data)

            return search.explore(start, quietly, **options)
        # A fresh pool per search, so workers run the scenario's code as it is now.
        try:
            pool = self.scenario.pool(workers)
        except (OSError, NotImplementedError, ImportError) as exc:
            # A sandbox or a locked-down container that may not start processes.
            raise WorkersUnavailable(
                f"worker processes cannot be started here ({type(exc).__name__}: {exc}). "
                "workers=0 runs the search in this process"
            ) from exc
        ran = 0  # cases a worker has run

        def counted(run: Callable[[Any], Any], wanted: list[Any]) -> Iterable[Any]:
            nonlocal ran
            for result in pool.map(run, wanted):
                ran += 1
                yield result

        try:
            with pool:
                result = search.explore(start, self.run_in_worker, each=counted, **options)
        except BrokenProcessPool as exc:
            if ran:
                raise WorkersUnavailable(
                    f"a worker process died after the workers had run {ran} cases. Something "
                    "in the case it was running ended the process: memory ran out, or native "
                    "code crashed. workers=0 runs the search in this process, where that case "
                    "can be seen"
                ) from exc
            raise WorkersUnavailable(
                "a worker process died before any had run a case. A worker is a fresh "
                "interpreter that imports this process's main module, so a script that searches "
                'with workers must do so under `if __name__ == "__main__":`, and cannot be run '
                "from standard input or an interactive session. workers=0 runs the search "
                "in this process"
            ) from exc
        if (isolated := self._isolated(found.reference)) is not None:
            search.confirm_failures(result, isolated)
        return result

    def _suited(self, reference: str | None) -> int:
        """Workers for a search that names no number: one per processor for a scenario that
        can be imported, and none where one worker would be no faster than this process."""
        try:
            self.scenario.importable(reference, "search in worker processes")
        except ValueError:
            return 0
        workers = search.default_workers()
        return workers if workers > 1 else 0

    def cross_check(
        self,
        source: str | Case | Callable[[], Case] | ScenarioBase[Any],
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        runs: int = 3,
        tolerance: crosscheck.Tolerance | None = None,
    ) -> crosscheck.CrossCheck:
        """Compare one virtual-clock run of a scenario with ``runs`` real-clock runs.
        A real-clock run takes as long as the conversation it scripts. Raises ``InvalidRun``
        if the virtual run is not valid evidence, ``ValueError`` if the case is refused."""
        found = self.scenario.Scenario.of(source)
        if runs < 1:
            raise ValueError(f"a cross-check makes at least one real-clock run; got {runs}")
        same_scenario(found.reference, data)

        def built() -> tuple[Case, int]:
            made = found.make() if data is None else found.build(data)
            return made, seeded(data, seed)

        scripted, with_seed = built()
        with self.quiet():
            if (
                data is None
                and isinstance(scripted, ScriptedCase)
                and any(isinstance(s, Turn) for s in scripted.speeches)
            ):
                data = self.scenario.describe(scripted, found.name, with_seed)
                scripted = found.build(data)
            virtual = self.run_case(scripted, seed=with_seed).events
        tol = crosscheck.Tolerance() if tolerance is None else tolerance
        real: list[list[dict[str, Any]]] = []
        comparisons: list[crosscheck.Comparison] = []
        virtual_rules = crosscheck.broken(virtual)
        for _ in range(runs):
            scripted, with_seed = built()
            try:
                with self.quiet():
                    result = self.run_case(
                        scripted, seed=with_seed, virtual=False, require_valid=False
                    )
            except asyncio.TimeoutError:
                real.append([])
                comparisons.append(
                    crosscheck.Comparison(
                        (),
                        0,
                        virtual_rules,
                        (),
                        unusable=(f"the real-clock run timed out after {REAL_CLOCK_TIMEOUT:g} s",),
                    )
                )
            else:
                real.append(result.events)
                comparisons.append(crosscheck.compare(virtual, result.events, tol))
        return crosscheck.CrossCheck(virtual, tuple(real), tuple(comparisons), tol)

    def keep(
        self,
        found: search.Exploration,
        rule: Predicate | str,
        directory: Path | str,
        *,
        repeats: int = 3,
    ) -> bundle.Bundle:
        """Reduce a case that breaks ``rule`` and write it to ``directory`` as a bundle. Raises
        ``ValueError`` if the scenario is not importable or no case breaks the rule every time."""
        predicate = Predicate.parse(rule) if isinstance(rule, str) else rule
        bundle.check_bundle_predicate(predicate)
        reference = self.scenario.importable(found.case["scenario"], "keep a failure as a bundle")
        breaking = [tried.candidate.case for tried in found.breaking(predicate)]
        if not breaking and predicate in found.original.failures:
            breaking = [found.case]  # it breaks as given, and nowhere the search went
        if predicate.contract == "METAMORPHIC" and found.metamorphic is not None:
            breaking = [
                mf.case
                for mf in found.metamorphic.failures
                if mf.predicate == predicate and mf.case is not None
            ]
        if not breaking:
            raise ValueError(f"the search found no case that breaks {predicate}")
        author = (
            found.case
            if predicate.contract == "METAMORPHIC"
            else self.scenario.default(reference, found.case["seed"])
        )
        directory = Path(directory)
        reduced = found.shrunk.get(predicate)
        with self.quiet(), turn_cache():
            bundle.capture(
                directory,
                reduced.case if reduced is not None else nearest(author, breaking),
                found.runner,
                predicate,
                author=author,
                repeats=repeats,
                expect=found.runner.expect,
                environment=self.scenario.environment(),
                scenario_digest=self.scenario.fingerprint(reference),
                confirm=self._isolated(reference),
            )
        return bundle.load(directory)

    def metamorphic(
        self,
        source: str | Case | Callable[[], Case] | ScenarioBase[Any],
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        relations: Iterable[str] = metamorphic.RELATIONS,
        shrink: bool = True,
        max_runs: int | None = None,
        wait_us: int = search.WAIT_US,
    ) -> metamorphic.MetamorphicReport:
        """Run zero-config metamorphic relations (noise invariance, keyed retry idempotency)
        on a scenario and shrink any violation."""
        found = self.scenario.Scenario.of(source)
        same_scenario(found.reference, data)
        start = found.default(seeded(None, seed)) if data is None else data
        seeded(data, seed)

        def quietly(case_data: dict[str, Any]) -> list[dict[str, Any]]:
            with self.quiet():
                return found.run(case_data)

        return metamorphic.metamorphic(
            start, quietly, relations=relations, shrink=shrink, max_runs=max_runs, wait_us=wait_us
        )

    def diff(
        self,
        source_a: str | Case | Callable[[], Case] | ScenarioBase[Any],
        source_b: str | Case | Callable[[], Case] | ScenarioBase[Any],
        *,
        data: dict[str, Any] | None = None,
        seed: int | None = None,
        aspects: Sequence[str] = ("effects",),
        variables: Iterable[str] = search.DEFAULT_VARIABLES,
        faults: Iterable[str] | None = (),
        fault_profile: str | None = None,
        max_runs: int | None = None,
        shrink: bool = True,
        random: int = 0,
        workers: int | None = None,
    ) -> diff.DiffResult:
        """Run differential search between two scenarios and shrink any divergence."""
        a = self.scenario.Scenario.of(source_a)
        b = self.scenario.Scenario.of(source_b)
        start = a.default(seeded(None, seed)) if data is None else data
        seeded(data, seed)

        check_samples(random)
        if workers is not None and workers < 0:
            raise ValueError(f"workers must be nonnegative; got {workers}")
        kinds, resolved = search.check_arguments(
            start, variables, faults, fault_profile=fault_profile
        )
        options: dict[str, Any] = {
            "aspects": aspects,
            "variables": kinds,
            "faults": resolved,
            "random": random,
            "max_runs": max_runs,
            "shrink": shrink,
            "label_a": a.reference or "scenario A",
            "label_b": b.reference or "scenario B",
        }
        count = (
            min(self._suited(a.reference), self._suited(b.reference))
            if workers is None
            else workers
        )
        if count:
            ref_a = self.scenario.importable(a.reference, "diff in worker processes")
            ref_b = self.scenario.importable(b.reference, "diff in worker processes")
            try:
                with self.scenario.pool(count) as pool:
                    return diff.diff_runs(
                        start,
                        functools.partial(_run_for_scenario, self.run_in_worker, ref_a),
                        functools.partial(_run_for_scenario, self.run_in_worker, ref_b),
                        each_a=pool.map,
                        each_b=pool.map,
                        **options,
                    )
            except (
                BrokenProcessPool,
                OSError,
                NotImplementedError,
                ImportError,
                WorkersUnavailable,
            ) as exc:
                if workers is not None:
                    raise WorkersUnavailable(f"diff workers unavailable: {exc}") from exc
        with self.quiet():
            return diff.diff_runs(start, a.run, b.run, **options)

    def replay(self, directory: Path | str | bundle.Bundle, *, repeats: int = 3) -> bundle.Replay:
        """Run a bundle's reduced case again: ``reproduced`` if every run breaks its rule, ``clean``
        if its contract passes in every run. It imports and runs the bundle's scenario: replay
        only bundles you trust."""
        kept = directory if isinstance(directory, bundle.Bundle) else bundle.load(Path(directory))
        runner = self._isolated(kept.minimal["scenario"]) or self.scenario.run
        with self.quiet():
            return bundle.replay(
                kept, runner, repeats=repeats, fingerprint=self.scenario.fingerprint
            )


__all__ = ["AdapterAPI", "WorkersUnavailable", "function"]
