"""Human-readable text description of an ``Exploration`` search result."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..checker.labels import contract_title, label_of
from .results import Break

if TYPE_CHECKING:
    from .coverage import Exploration


def format_seconds(us: int) -> str:
    return f"{us / 1_000_000:.3f} s"


_ENDS = {
    "passes": "passes beyond it",
    "blocked": "no case exists beyond it",
    "reach": "still breaks where the search stopped",
}


def _end(end: str, unjudged: str | None) -> str:
    if unjudged is None:
        return _ENDS[end]
    if unjudged.startswith(("invalid:", "refused:", "error:")):
        return f"a run beyond it could not be judged, {unjudged}"
    return unjudged  # what the rule's contract made of the run beyond it


# What a search's runs were for, in the order its report lists them.
_PURPOSES = {
    "read": "to find where to put things",
    "cases": "for the cases",
    "confirm": "to confirm failures in a fresh process",
    "measure": "to measure the failures",
    "examples": "to read an example of each",
    "other": "for other reads",
}


def describe_exploration(
    exploration: Exploration,
    found: list[Break] | None = None,
    unjudged: dict[str, str] | None = None,
    *,
    allow: set[str] | None = None,
) -> str:
    """What the search found, as text for a person."""
    found = exploration.breaks() if found is None else found
    header = (exploration.runner.ledger(exploration.case) or [{"data": {}}])[0]["data"]
    framework = header.get("framework", {})
    on = f" on {framework.get('name')} {framework.get('version')}" if framework else ""
    counts = exploration.summary()
    of = f" of {counts['candidates'] + exploration.not_run}" if exploration.not_run else ""
    decision = exploration.decision(found, unjudged or {}, allow or set())
    lines = [
        (
            f"{header.get('case', 'the case')}{on}: {counts['candidates']}{of} cases tried, "
            f"{counts['ran']} judged, {len(decision.broken)} contract rule(s) broken"
        )
    ]
    if exploration.original.session_scope:
        lines.append(exploration.original.session_scope)
    made = exploration.runner.by_purpose
    purposes = [f"{made[p]} {why}" for p, why in _PURPOSES.items() if made.get(p)]
    lines.append(f"    {exploration.runs} run(s): {', '.join(purposes)}")
    counted = exploration.by_contract()
    if counted:
        lines.append("    by contract: pass, fail, nothing to judge, evidence lost")
        for contract, tally in counted.items():
            counts_text = " ".join(f"{n:>5}" for n in tally.values())
            column = max(4, len(contract) + 1)
            lines.append(
                f"    {contract:<{column}}{counts_text}  {contract_title(contract)}".rstrip()
            )
    if not exploration.complete:
        left = [f"{exploration.not_run} case(s) not run"] if exploration.not_run else []
        left += (
            [f"{exploration.unmeasured} failure(s) not measured"] if exploration.unmeasured else []
        )
        spent = f"incomplete: the budget of {exploration.max_runs} runs was spent with "
        lines += ["", f"{spent}{' and '.join(left)}. Nothing is concluded about them"]
    for one in found:
        lines.append("")
        where = (
            f"in {one.candidates} case(s)"
            if one.candidates
            else "in the original case only (0 search candidates)"
        )
        label = label_of(one.predicate)
        lines.append(
            f"{one.predicate}  {where}"
            + ("  (at single instants only: same-instant order, not counted)" * one.instants_only)
            + (f"  — {label}" if label else "")
        )
        lines += [f"    {detail}" for detail in one.details]
        lines.append(f"    changed: {one.what}")
        others = [c for c in one.changed if c and c != one.what.partition(" at ")[0]]
        if others:
            lines.append(f"    also by changing: {'; '.join(others)}")
        widths = [
            f"    breaks with {w.variable}{f' under {w.under}' if w.under else ''}"
            f" from {format_seconds(w.lo_us)} ({_end(w.lo_end, w.lo_unjudged)})"
            f" to {format_seconds(w.hi_us)} ({_end(w.hi_end, w.hi_unjudged)})"
            for w in one.windows
        ]
        lines += list(dict.fromkeys(widths))
        if one.unmeasured:
            more = f"{one.unmeasured} more value(s)"
            lines.append(f"    breaks at {more}, which were not measured")
    skipped = exploration.not_judged()
    if skipped:
        cut = sum(group.cases for group in skipped)
        result = ""
        if exploration.nothing_judged:
            result = ", which leaves the search with no result"
        elif exploration.errored:
            result = f"; the search fails, since {exploration.errored} raised"
        lines += ["", f"not judged: {cut} of {counts['candidates']} cases{result}"]
        for group in skipped:
            lines.append(f"    {group.cases} {group.why}: {group.reason}")
            lines.append(f"        such as {group.example}")
    elif not exploration.tried and not exploration.not_run:
        lines += ["", "no case was tried, which leaves the search with no result"]
    if exploration.unread:
        fails = "; the search fails" if exploration.unreadable else ""
        said = (
            f"not read: {len(exploration.unread)} run(s) made to find where to put things could "
            f"not be judged, so the cases they would place were not tried{fails}"
        )
        lines += ["", said]
        lines += [
            f"    {one.run}: {one.outcome.why_not}: {one.outcome.reason}"
            for one in exploration.unread
        ]
    if unjudged:
        lines += ["", "required, with no pass or fail in the case as given:"]
        lines += [f"    {contract} {why}" for contract, why in unjudged.items()]
    return "\n".join(lines)


__all__ = ["describe_exploration", "format_seconds"]
