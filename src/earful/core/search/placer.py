"""Plan placements, run them within the budget and collect their outcomes."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Literal

from .. import case as cases
from ..case import Variable
from .coverage import Exploration, Plan, Tried, Unread
from .faults import Faulted, faulted_versions
from .pairs import in_pairs, under_profiles
from .random_search import check_samples, minimize_random_breaks, sample_random_candidates
from .runner import Each, Event, Outcome, Run, Runner

if TYPE_CHECKING:
    from ..temporal import Expectation
from .space import (
    _MOVED_BY,
    DELAY_LIMIT_US,
    OFFSETS_US,
    STRETCH_US,
    Candidate,
    Handle,
    Placement,
    candidates,
    delay_handles,
    hangup_handle,
    speech_handles,
    transitions,
)

ReadMode = Literal["required", "paired", "speculative"]

PRESETS = ("standard", "quick", "thorough")
DEFAULT_VARIABLES = ("speech.position", *cases.DELAY_KINDS, cases.HANGUP)
# How long the caller of a write waits, when a search adds a timeout or a drop.
WAIT_US = 1_000_000

WORKERS_VARIABLE = "EARFUL_WORKERS"


def default_workers() -> int:
    """How many worker processes a search starts by default: one per processor, or what
    ``EARFUL_WORKERS`` gives, where 0 means none. Raises ``ValueError`` for anything else."""
    given = os.environ.get(WORKERS_VARIABLE, "").strip()
    if not given:
        return os.cpu_count() or 1
    try:
        workers = int(given)
    except ValueError:
        workers = -1
    if workers < 0:
        raise ValueError(f"{WORKERS_VARIABLE} is a number of processes, 0 for none; got {given!r}")
    return workers


def check_arguments(
    case: cases.Case,
    variables: Iterable[str],
    faults: Iterable[str] | None,
    *,
    fault_profile: str | None = None,
    preset: str | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Check what a search is asked for before anything runs. Returns the variables and the
    faults. Raises ``ValueError`` for an invalid case or an unknown variable or fault."""
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"unknown preset {preset!r}; choose from {list(PRESETS)}")
    errors = cases.validate(case)
    if errors:
        raise ValueError("not an earful.case/1 document: " + "; ".join(errors))
    kinds = tuple(variables)
    known = (*cases.SPEECH_KINDS, *cases.DELAY_KINDS, cases.HANGUP)
    unknown = sorted(set(kinds) - set(known))
    if unknown:
        raise ValueError(f"unknown variables {unknown}; choose from {list(known)}")
    if fault_profile is not None and fault_profile not in cases.FAULT_PROFILES:
        raise ValueError(
            f"unknown fault_profile {fault_profile!r}; choose from {list(cases.FAULT_PROFILES)}"
        )
    if faults is None:
        fault_kinds = cases.FAULT_PROFILES[fault_profile or "backend"]
    else:
        fault_kinds = tuple(faults)
        if fault_profile is not None:
            fault_kinds = tuple(dict.fromkeys((*fault_kinds, *cases.FAULT_PROFILES[fault_profile])))
    unknown = sorted(set(fault_kinds) - set(cases.ALL_FAULT_KINDS))
    if unknown:
        raise ValueError(f"unknown faults {unknown}; choose from {list(cases.ALL_FAULT_KINDS)}")
    return kinds, fault_kinds


def explore(
    case: cases.Case,
    run: Run,
    *,
    variables: Iterable[str] = DEFAULT_VARIABLES,
    faults: Iterable[str] | None = None,
    fault_profile: str | None = None,
    pairs: bool = False,
    profiles: int = 0,
    random: int = 0,
    speeches: Iterable[int] | None = None,
    moments: Iterable[str] | None = None,
    offsets_us: Iterable[int] | None = None,
    words: bool = True,
    delay_limit_us: int = DELAY_LIMIT_US,
    wait_us: int = WAIT_US,
    stretch_us: int = STRETCH_US,
    each: Each = map,
    max_runs: int | None = None,
    planned: Callable[[Plan], None] | None = None,
    expect: Sequence[Expectation] = (),
    metamorphic: bool | Iterable[str] = False,
    preset: str | None = None,
) -> Exploration:
    """Search ``case`` for the timings and faults at which it breaks a contract.

    Moves each of ``variables`` beside every transition and adds each of ``faults`` to each
    backend write (and provider occurrences when ``fault_profile="providers"``/``"all"`` or
    explicit provider faults are named). ``pairs`` also tries two changes at once, and
    ``profiles`` moves the speeches again under that many seeded redraws of the provider delays.
    ``metamorphic=True`` additionally runs zero-config metamorphic sweeps. ``planned`` is told
    what is about to run. The baseline reads needed to place single changes always run.
    ``max_runs`` limits paired placement reads, candidate runs and window measurements.
    A search that runs out of budget before finishing is not ``complete``."""
    kinds, fault_kinds = check_arguments(
        case, variables, faults, fault_profile=fault_profile, preset=preset
    )
    default_word_offsets = offsets_us is None and preset not in ("quick", "thorough")
    if offsets_us is None:
        offsets_us = (0,) if preset == "quick" else OFFSETS_US
    if preset == "quick":
        words = False
    check_samples(random)
    from ..bundle_relation import parse_relations

    meta_rels = parse_relations(metamorphic)
    wanted_speeches, wanted_moments = _wanted(case, speeches, moments, profiles, max_runs)
    for name, value, least in (
        ("delay_limit_us", delay_limit_us, 1),
        ("wait_us", wait_us, 0),  # 0 gives up at once
        ("stretch_us", stretch_us, 0),  # 0 makes nothing slow
    ):
        if type(value) is not int or value < least:
            raise ValueError(f"{name} is a number of microseconds, at least {least}; got {value!r}")
    runner = Runner(run, expect=expect)
    runner.purpose = "read"
    events = runner.ledgers([case], each)[0]
    original = runner.outcome(case)
    if events is None:
        raise ValueError(f"the case as given cannot be searched: {original.reason}")
    placer = _Placer(
        case,
        runner,
        kinds,
        tuple(offsets_us),
        words=words,
        default_word_offsets=default_word_offsets,
        delay_limit_us=delay_limit_us,
        each=each,
        wanted_speeches=wanted_speeches,
        wanted_moments=wanted_moments,
        max_runs=max_runs,
    )
    delay_kinds = [k for k in kinds if k in cases.DELAY_KINDS]
    placer.place(case, delay_handles(events, delay_kinds), events, "")
    placer.move_speeches(case, events, "")
    placer.move_hangup(case, events, "")
    faulted, under = placer.under_faults(events, fault_kinds, wait_us)
    if pairs or preset == "thorough":
        in_pairs(placer, events, faulted, under, fault_kinds, wait_us, stretch_us)
    under_profiles(placer, events, profiles, wait_us=wait_us)
    for candidate in sample_random_candidates(
        case,
        events,
        kinds,
        fault_kinds,
        samples=random,
        wait_us=wait_us,
        delay_limit_us=delay_limit_us,
        speeches=wanted_speeches,
        moments=wanted_moments,
    ):
        placer.keep(candidate)
    found = _run_found(placer, original, max_runs, planned)
    if random:
        minimize_random_breaks(case, found, max_runs=max_runs)
    if meta_rels:
        from ..metamorphic import metamorphic as run_metamorphic

        remaining = None if max_runs is None else max(0, max_runs - runner.runs)
        m_report = run_metamorphic(
            case,
            runner,
            relations=meta_rels,
            max_runs=remaining,
            wait_us=wait_us,
            delay_limit_us=delay_limit_us,
        )
        found.attach_metamorphic(m_report)
    return found


def _wanted(
    case: cases.Case,
    speeches: Iterable[int] | None,
    moments: Iterable[str] | None,
    profiles: int,
    max_runs: int | None,
) -> tuple[set[int] | None, set[str] | None]:
    """The speeches and moments a search is limited to. Raises ``ValueError`` for an
    unknown one, a budget below one run or a number of profiles that is not one."""
    if max_runs is not None and max_runs < 1:
        raise ValueError(f"max_runs is a number of runs, at least 1; got {max_runs}")
    if type(profiles) is not int or profiles < 0:
        raise ValueError(f"profiles is a number of profiles, 0 for none; got {profiles!r}")
    wanted_moments = None if moments is None else set(moments)
    known = sorted({moment for moved in _MOVED_BY.values() for moment in moved})
    unknown = sorted(map(repr, (wanted_moments or set()) - set(known)))
    if unknown:
        raise ValueError(f"unknown moments {', '.join(unknown)}; choose from {known}")
    wanted_speeches = None if speeches is None else set(speeches)
    count = len(case["speeches"])
    unknown = [repr(s) for s in wanted_speeches or () if type(s) is not int or not 0 <= s < count]
    if unknown:
        raise ValueError(
            f"no speech {', '.join(sorted(unknown))}: the case has {count}, numbered from 0"
        )
    return wanted_speeches, wanted_moments


class _Placer:
    """Reads runs of a case and its variants, and collects a candidate for each place a
    handle can be put beside a transition."""

    def __init__(
        self,
        case: cases.Case,
        runner: Runner,
        kinds: tuple[str, ...],
        offsets: tuple[int, ...],
        *,
        words: bool,
        default_word_offsets: bool,
        delay_limit_us: int,
        each: Each,
        wanted_speeches: set[int] | None,
        wanted_moments: set[str] | None,
        max_runs: int | None,
    ) -> None:
        self.case, self.runner, self.kinds, self.offsets = case, runner, kinds, offsets
        self.words, self.delay_limit_us, self.each = words, delay_limit_us, each
        self.placement_offsets = None if default_word_offsets else offsets
        self.wanted_speeches, self.wanted_moments = wanted_speeches, wanted_moments
        self.speech_kinds = [k for k in kinds if k in cases.SPEECH_KINDS]
        self.found: dict[str, Candidate] = {}
        self.impossible: list[Placement] = []
        self.unread: dict[str, Unread] = {}
        self.not_built: list[str] = []
        self.max_runs = max_runs
        self.skipped_reads: set[str] = set()

    def read(
        self, wanted: list[tuple[str, cases.Case]], *, mode: ReadMode = "required"
    ) -> list[list[Event] | None]:
        """Read timelines for placement. Paired reads share the remaining budget."""
        deferred: set[str] = set()
        if mode != "required" and self.max_runs is not None:
            remaining = max(0, self.max_runs - self.runner.runs)
            fresh = dict.fromkeys(
                cases.canonical(one) for _, one in wanted if not self.runner.seen(one)
            )
            deferred = set(list(fresh)[remaining:])
            self.skipped_reads.update(deferred)
        ready = (
            [(name, one) for name, one in wanted if cases.canonical(one) not in deferred]
            if deferred
            else wanted
        )
        produced = self.runner.ledgers([one for _, one in ready], self.each)
        if self.skipped_reads:
            self.skipped_reads.difference_update(cases.canonical(one) for _, one in ready)
        for (name, one), ledger in zip(ready, produced):
            if ledger is not None:
                continue
            outcome = self.runner.outcome(one)
            if mode != "speculative" or outcome.error is not None:
                self.unread.setdefault(cases.canonical(one), Unread(name, outcome))
        if not deferred:
            return produced
        available = iter(produced)
        return [None if cases.canonical(one) in deferred else next(available) for _, one in wanted]

    def keep(self, candidate: Candidate) -> None:
        key = cases.canonical(candidate.case)
        if key == cases.canonical(self.case):
            return
        if key in self.found:
            self.found[key].placements += candidate.placements
        else:
            self.found[key] = candidate

    def place(
        self,
        on: cases.Case,
        handles: list[Handle],
        against: list[Event],
        base: str,
        coarse: bool = False,
        apart: bool = False,
    ) -> None:
        """A coarse placing is at each transition itself, the ends of played words left out.
        ``apart`` says ``against`` is a run without the handles."""
        tried, cannot = candidates(
            on,
            handles,
            transitions(against, words=self.words and not coarse),
            offsets_us=(0,) if coarse else self.placement_offsets,
            delay_limit_us=self.delay_limit_us,
            base=base,
            apart=apart,
        )
        self.impossible.extend(cannot)
        for candidate in tried:
            self.keep(candidate)

    def move_speeches(
        self,
        on: cases.Case,
        produced: list[Event],
        base: str,
        coarse: bool = False,
        *,
        after: int = -1,
        mode: ReadMode = "required",
    ) -> None:
        """A speech races with the run it would interrupt: the one without it."""
        wanted_speeches, wanted_moments = self.wanted_speeches, self.wanted_moments
        moved = [
            index
            for index in (range(len(on["speeches"])) if self.speech_kinds else ())
            if index > after and (wanted_speeches is None or index in wanted_speeches)
        ]
        of = base or "the case as given"
        without = self.read(
            [(f"{of}, without speech {i}", cases.without_speech(on, i)) for i in moved],
            mode=mode,
        )
        for index, alone in zip(moved, without):
            handles = speech_handles(on, index, produced, self.speech_kinds)
            if wanted_moments is not None:
                handles = [h for h in handles if h.moment in wanted_moments]
            if alone is not None:  # else it is noted as not read
                self.place(on, handles, alone, base, coarse, apart=True)

    def move_hangup(
        self,
        on: cases.Case,
        produced: list[Event],
        base: str,
        coarse: bool = False,
        *,
        mode: ReadMode = "required",
    ) -> None:
        """A hangup cuts short the run in which the user stays."""
        if cases.HANGUP not in self.kinds:
            return
        stays: list[Event] | None = produced
        if on["hangup_us"] is not None:
            of = base or "the case as given"
            stays = self.read([(f"{of}, without the hangup", cases.without_hangup(on))], mode=mode)[
                0
            ]
        if stays is not None:
            self.place(on, [hangup_handle(on, stays)], stays, base, coarse, apart=True)

    def under_faults(
        self, events: list[Event], fault_kinds: tuple[str, ...], wait_us: int
    ) -> tuple[list[Faulted], dict[str, list[Event]]]:
        """Each fault on each write, and the times its run makes worth moving: when the caller
        gave up, and when the write commits. Returns the faulted cases and their runs."""
        faulted = faulted_versions(
            self.case,
            events,
            fault_kinds,
            wait_us,
            delay_limit_us=self.delay_limit_us,
            not_built=self.not_built,
        )
        for one in faulted:
            self.keep(Candidate(one.case, None, None, base=one.label))
        under: dict[str, list[Event]] = {}  # label -> the run with that fault in place
        with_faults = self.read([(one.label, one.case) for one in faulted])
        for one, produced in zip(faulted, with_faults):
            if produced is None:
                continue
            under[one.label] = produced
            if not one.backend:
                continue
            gave_up = next(
                (
                    e
                    for e in produced
                    if e["kind"] == "effect.timed_out" and e["data"]["request"] == one.nth
                ),
                None,
            )
            if gave_up is not None:
                handle = Handle(
                    Variable(cases.WAIT, one.nth),
                    "gave_up",
                    gave_up["t_us"],
                    gave_up["data"]["after_us"],
                )
                self.place(one.case, [handle], produced, one.label)
            if one.as_written:
                commits = [
                    h
                    for h in delay_handles(produced, ["backend.latency"])
                    if h.variable.index == one.nth
                ]
                self.place(one.case, commits, produced, one.label)
        return faulted, under


def _run_found(
    placer: _Placer,
    original: Outcome,
    max_runs: int | None,
    planned: Callable[[Plan], None] | None,
) -> Exploration:
    """Run the candidates the budget leaves room for, after saying what is about to run."""
    runner = placer.runner
    candidates = placer.found
    fresh = [key for key, candidate in candidates.items() if not runner.seen(candidate.case)]
    plan = Plan(
        placements=sum(len(c.placements) for c in candidates.values()),
        cases=len(candidates),
        to_run=len(fresh),
        runs=runner.runs,
        max_runs=max_runs,
    )
    if planned is not None:
        planned(plan)
    dropped = set(fresh[plan.covered :])
    todo = [c for key, c in candidates.items() if key not in dropped]
    with runner.counting("cases"):
        outcomes = runner.many([c.case for c in todo], placer.each)
    runner.purpose = "other"
    tried = [Tried(c, o) for c, o in zip(todo, outcomes)]
    return Exploration(
        placer.case,
        original,
        tried,
        placer.impossible,
        placer.offsets,
        runner,
        max_runs,
        not_run=len(dropped | placer.skipped_reads),
        unread=list(placer.unread.values()),
        not_built=list(placer.not_built),
        delay_limit_us=placer.delay_limit_us,
    )
