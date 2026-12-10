"""Read altered timelines for searches that combine changes."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import islice, zip_longest
from random import Random
from typing import TYPE_CHECKING

from .. import case as cases
from .faults import Faulted, faulted_versions, variant_faults
from .runner import Event
from .space import STRETCHED, Candidate, candidates, delay_handles, speech_handles, transitions

if TYPE_CHECKING:
    from .placer import _Placer


_FIRST_MOVES = 24


def _interleave(groups: Iterable[list[Candidate]]) -> Iterator[Candidate]:
    for group in zip_longest(*groups):
        yield from (item for item in group if item is not None)


def _boundary_pairs(placer: _Placer, events: list[Event], clean: cases.Case) -> None:
    has_hangup = cases.HANGUP in placer.kinds
    if not (placer.speech_kinds or has_hangup):
        return
    speech_ids = [
        i
        for i in range(len(clean["speeches"]))
        if placer.wanted_speeches is None or i in placer.wanted_speeches
    ]
    # Sample distinct first moves across handles instead of exhausting the first handle.
    targets = transitions(events, words=False)
    delays = [
        candidates(clean, [handle], targets, offsets_us=(0,), delay_limit_us=placer.delay_limit_us)[
            0
        ]
        for handle in delay_handles(events, (k for k in placer.kinds if k in cases.DELAY_KINDS))
    ]
    earlier = speech_ids if has_hangup else speech_ids[:-1]
    if "speech.position" not in placer.kinds:
        earlier = []
    without = placer.read(
        [
            (f"first boundary move, without speech {i}", cases.without_speech(clean, i))
            for i in earlier
        ],
        mode="speculative",
    )
    speeches = []
    for i, alone in zip(earlier, without):
        if alone is None:
            continue
        handles = [
            h
            for h in speech_handles(clean, i, events, ("speech.position",))
            if h.moment in ("interrupt", "turn_end")
            and (placer.wanted_moments is None or h.moment in placer.wanted_moments)
        ]
        moved, _ = candidates(
            clean,
            handles,
            transitions(alone, words=False),
            offsets_us=(0,),
            apart=True,
        )
        speeches.append(moved)
    moves = list(islice(_interleave([*delays, *speeches]), _FIRST_MOVES))
    for move in moves:
        placer.keep(move)
    named = [(f"{move.variable} at {move.value_us} us", move.case) for move in moves]
    produced_runs = placer.read(named, mode="speculative")
    for move, (label, variant), produced in zip(moves, named, produced_runs):
        if produced is None or move.variable is None:
            continue
        after = move.variable.index if move.variable.kind == "speech.position" else -1
        placer.move_speeches(
            variant,
            produced,
            label,
            coarse=True,
            after=after,
            mode="speculative",
        )
        placer.move_hangup(variant, produced, label, coarse=True, mode="speculative")


def in_pairs(
    placer: _Placer,
    events: list[Event],
    faulted: list[Faulted],
    under: dict[str, list[Event]],
    fault_kinds: tuple[str, ...],
    wait_us: int,
    stretch_us: int,
) -> None:
    """Combine faults, stretches and boundary placements with other changes."""
    for one in faulted:
        if one.label in under:
            placer.move_speeches(one.case, under[one.label], one.label, mode="paired")
            placer.move_hangup(one.case, under[one.label], one.label, mode="paired")
    for one in faulted:
        if not one.backend:
            continue
        # A second fault goes on a later write of the run with the first: a retry is one.
        with_first = under.get(one.label, [])
        for two in faulted_versions(
            one.case,
            with_first,
            fault_kinds,
            wait_us,
            after=one.nth,
            delay_limit_us=placer.delay_limit_us,
            not_built=placer.not_built,
        ):
            placer.keep(Candidate(two.case, None, None, base=f"{one.label} + {two.label}"))
    base_clean = cases.without_faults(placer.case)
    to = min(stretch_us, placer.delay_limit_us)
    slow: list[tuple[str, cases.Case]] = []
    for delay in delay_handles(events, STRETCHED):
        longer = cases.with_value(base_clean, delay.variable, to)
        if delay.value_us < to and longer is not None:
            label = f"{delay.variable}, stretched"
            slow.append((label, longer))
            placer.keep(Candidate(longer, None, None, base=label))
    slowed = placer.read(slow, mode="paired")
    for (label, longer), produced in zip(slow, slowed):
        if produced is not None:
            placer.move_speeches(longer, produced, label, coarse=True, mode="paired")
            placer.move_hangup(longer, produced, label, coarse=True, mode="paired")
            _place_variant_faults(placer, longer, produced, label, wait_us)
    clean_events = (
        events
        if base_clean == placer.case
        else placer.read([("without faults for boundary pairs", base_clean)], mode="speculative")[0]
    )
    if clean_events is not None:
        _boundary_pairs(placer, clean_events, base_clean)


def _place_variant_faults(
    placer: _Placer, variant: cases.Case, produced: list[Event], label: str, wait_us: int
) -> None:
    for f in variant_faults(
        placer.case,
        variant,
        produced,
        wait_us,
        delay_limit_us=placer.delay_limit_us,
        not_built=placer.not_built,
    ):
        placer.keep(Candidate(f.case, None, None, base=f"{label} + {f.label}"))


def under_profiles(placer: _Placer, events: list[Event], profiles: int, *, wait_us: int) -> None:
    """The speeches moved again under seeded redraws of every provider delay."""
    case = cases.without_faults(placer.case)
    applied = delay_handles(events, cases.DELAY_KINDS)
    redrawn: list[cases.Case] = []
    for number in range(1, profiles + 1):
        rng = Random(f"{case['seed']}:{number}")
        profile = case
        for handle in applied:
            most = min(placer.delay_limit_us, max(2 * handle.value_us, 1_000_000))
            drawn = rng.randrange(0, most + 1, 10_000)
            changed = cases.with_value(profile, handle.variable, drawn)
            profile = changed if changed is not None else profile
        redrawn.append(profile)
    named = [(f"profile {number}", profile) for number, profile in enumerate(redrawn, 1)]
    for number, (profile, produced) in enumerate(zip(redrawn, placer.read(named)), 1):
        if produced is not None:
            placer.keep(Candidate(profile, None, None, base=f"profile {number}"))
            placer.move_speeches(profile, produced, f"profile {number}")
            _place_variant_faults(placer, profile, produced, f"profile {number}", wait_us)
