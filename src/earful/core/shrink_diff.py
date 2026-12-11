"""Atomic differences between an author's scenario and a modified case, for delta-debugging."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from . import case as cases
from . import case_rules as rules
from .case import Variable


@dataclass(frozen=True)
class Difference:
    """One way a case differs from the scenario its author wrote."""

    label: str  # for a person: "speech 'Stop.' moved to 3140000 us"
    target: tuple[Any, ...]  # what it changes: ("speech", n, "start"), ("setting", name), ...
    value: Any = None  # what it changes it to


def _pairs(author: cases.Case, found: cases.Case) -> list[tuple[int | None, int | None]]:
    # (author index, found index) pairs; None on a side for a speech the other does not have.
    # Reserve unchanged speeches before matching edited repetitions of the same words.
    by_time = {speech["start_us"]: i for i, speech in enumerate(author["speeches"])}
    identical = {}
    for j, speech in enumerate(found["speeches"]):
        i = by_time.get(speech["start_us"])
        if i is not None and author["speeches"][i] == speech:
            identical[j] = i
    taken = set(identical.values())
    out: list[tuple[int | None, int | None]] = []
    for j, theirs in enumerate(found["speeches"]):
        if j in identical:
            out.append((identical[j], j))
            continue
        match = next(
            (
                i
                for i, ours in enumerate(author["speeches"])
                if i not in taken and ours["transcript"] == theirs["transcript"]
            ),
            None,
        )
        if match is not None:
            taken.add(match)
        out.append((match, j))
    out += [(i, None) for i in range(len(author["speeches"])) if i not in taken]
    return out


def differences(author: cases.Case, found: cases.Case) -> list[Difference]:
    """Every difference between ``found`` and ``author``, each small enough to undo alone."""
    out: list[Difference] = []
    for i, j in _pairs(author, found):
        if j is None:
            out.append(
                Difference(
                    f"speech {author['speeches'][i]['transcript']!r} dropped",
                    ("speech", i, "dropped"),
                )
            )
            continue
        theirs = found["speeches"][j]
        words = theirs["transcript"] or "(noise)"
        if i is None:
            out.append(
                Difference(
                    f"speech {words!r} added at {theirs['start_us']} us",
                    ("added", j),
                    copy.deepcopy(theirs),
                )
            )
            continue
        ours = author["speeches"][i]
        if theirs["start_us"] != ours["start_us"]:
            out.append(
                Difference(
                    f"speech {words!r} moved to {theirs['start_us']} us",
                    ("speech", i, "start"),
                    theirs["start_us"],
                )
            )
        length = theirs["end_us"] - theirs["start_us"]
        if length != ours["end_us"] - ours["start_us"]:
            out.append(
                Difference(f"speech {words!r} lasting {length} us", ("speech", i, "length"), length)
            )
        for name in ("stt_delay_us", "expects_reply", "backchannel", "retires"):
            if theirs[name] != ours[name]:
                out.append(
                    Difference(
                        f"speech {words!r} with {name} {theirs[name]!r}",
                        ("speech", i, name),
                        copy.deepcopy(theirs[name]),
                    )
                )
    if author["hangup_us"] != found["hangup_us"]:
        to = found["hangup_us"]
        out.append(
            Difference(
                "the user stays" if to is None else f"the user hangs up at {to} us", ("hangup",), to
            )
        )
    ours_delays = {(d["of"], d["nth"]): d["us"] for d in author["delays"]}
    theirs_delays = {(d["of"], d["nth"]): d["us"] for d in found["delays"]}
    for key in sorted(ours_delays.keys() | theirs_delays.keys()):
        if ours_delays.get(key) != theirs_delays.get(key):
            to = theirs_delays.get(key)
            label = f"{key[0]} {key[1]} " + (
                "left to the scenario's code" if to is None else f"declared as {to} us"
            )
            out.append(Difference(label, ("delay", *key), to))

    def _fault_tuple(f: dict[str, Any]) -> tuple[Any, ...]:
        return (f["of"], f["us"], f["applied"]) if "applied" in f else (f["of"], f["us"])

    ours_faults = {
        (rules.fault_scope(f["of"]), f["nth"]): _fault_tuple(f) for f in author["faults"]
    }
    theirs_faults = {
        (rules.fault_scope(f["of"]), f["nth"]): _fault_tuple(f) for f in found["faults"]
    }
    for fkey in sorted(ours_faults.keys() | theirs_faults.keys()):
        if ours_faults.get(fkey) != theirs_faults.get(fkey):
            scope, nth = fkey
            to = theirs_faults.get(fkey)
            if to is None:
                label = (
                    f"backend write {nth} without its fault"
                    if scope == "backend"
                    else f"{scope} {nth} without its fault"
                )
            elif scope == "backend":
                applied_note = f", applied={to[2]}" if len(to) > 2 else ""
                label = (
                    f"{to[0]} on backend write {nth}"
                    + ("" if to[1] is None else f", the caller waiting {to[1]} us")
                    + applied_note
                )
            else:
                label = f"{to[0]} #{nth}" + ("" if to[1] is None else f" ({to[1]} us)")
            out.append(Difference(label, ("fault", scope, nth), to))
    for name in sorted(author["settings"].keys() | found["settings"].keys()):
        if author["settings"].get(name) != found["settings"].get(name):
            out.append(
                Difference(
                    f"setting {name} = {found['settings'].get(name)!r}",
                    ("setting", name),
                    found["settings"].get(name),
                )
            )
    for contract in sorted(author["contracts"].keys() | found["contracts"].keys()):
        if author["contracts"].get(contract) != found["contracts"].get(contract):
            out.append(
                Difference(
                    f"contract policy of {contract} changed",
                    ("contract", contract),
                    copy.deepcopy(found["contracts"].get(contract)),
                )
            )
    if author["seed"] != found["seed"]:
        out.append(Difference(f"seed {found['seed']}", ("seed",), found["seed"]))
    return out


def applied(author: cases.Case, chosen: Sequence[Difference]) -> cases.Case:
    """``author`` with only the ``chosen`` differences. The result may not be a valid case."""
    out = copy.deepcopy(author)
    drafts: list[dict[str, Any] | None] = [
        {**s, "length": s["end_us"] - s["start_us"], "_orig_idx": i}
        for i, s in enumerate(out["speeches"])
    ]
    added: list[dict[str, Any]] = []
    delays = {(d["of"], d["nth"]): d["us"] for d in out["delays"]}
    faults: dict[tuple[str, int], tuple[Any, ...]] = {
        (rules.fault_scope(f["of"]), f["nth"]): (
            (f["of"], f["us"], f["applied"]) if "applied" in f else (f["of"], f["us"])
        )
        for f in out["faults"]
    }
    touched_faults: set[tuple[str, int]] = set()
    for difference in chosen:
        target, to = difference.target, difference.value
        if target[0] == "added":
            added.append({**copy.deepcopy(to), "_orig_idx": None})
        elif target[0] == "speech" and target[2] == "dropped":
            drafts[target[1]] = None
        elif target[0] == "speech":
            draft = drafts[target[1]]
            if draft is not None:
                draft[{"start": "start_us"}.get(target[2], target[2])] = copy.deepcopy(to)
        elif target[0] == "hangup":
            out["hangup_us"] = to
        elif target[0] == "delay":
            delays.pop(target[1:], None) if to is None else delays.__setitem__(target[1:], to)
        elif target[0] == "fault":
            fkey = (target[1], target[2]) if len(target) == 3 else ("backend", target[1])
            touched_faults.add(fkey)
            faults.pop(fkey, None) if to is None else faults.__setitem__(fkey, tuple(to))
        elif target[0] == "setting":
            out["settings"].pop(target[1], None) if to is None else out["settings"].__setitem__(
                target[1], to
            )
        elif target[0] == "contract":
            out["contracts"].pop(target[1], None) if to is None else out["contracts"].__setitem__(
                target[1], copy.deepcopy(to)
            )
        elif target[0] == "seed":
            out["seed"] = to
    tagged_speeches: list[tuple[int | None, dict[str, Any]]] = [
        (sp.pop("_orig_idx"), sp) for sp in added
    ]
    for draft in drafts:
        if draft is not None:
            orig_idx = draft.pop("_orig_idx")
            length = draft.pop("length")
            tagged_speeches.append((orig_idx, {**draft, "end_us": draft["start_us"] + length}))
    tagged_speeches.sort(key=lambda pair: pair[1]["start_us"])
    out["speeches"] = [sp for _orig, sp in tagged_speeches]
    old_to_new_nth = {
        orig_idx + 1: new_idx + 1
        for new_idx, (orig_idx, _sp) in enumerate(tagged_speeches)
        if orig_idx is not None
    }
    renumbered: dict[tuple[str, int], tuple[Any, ...]] = {}
    for fkey, spec in faults.items():
        scope, nth = fkey
        if fkey not in touched_faults and spec[0] in cases.SPEECH_FAULT_KINDS:
            new_nth = old_to_new_nth.get(nth)
            if new_nth is None:
                continue
            target_key = (scope, new_nth)
            if target_key not in touched_faults:
                renumbered[target_key] = spec
        else:
            renumbered[fkey] = spec
    out["delays"] = [{"of": of, "nth": nth, "us": us} for (of, nth), us in sorted(delays.items())]
    out["faults"] = sorted(
        (
            {
                "of": spec[0],
                "nth": nth,
                "us": spec[1],
                **({"applied": spec[2]} if len(spec) > 2 else {}),
            }
            for (_scope, nth), spec in renumbered.items()
        ),
        key=lambda f: (f["of"], f["nth"]),
    )
    return out


def nearest(author: cases.Case, found: Sequence[cases.Case]) -> cases.Case:
    """The failing case nearest ``author``: fewest differences, then least time moved."""

    def distance(case: cases.Case) -> tuple[int, int]:
        moved = sum(
            abs(d.value - cases.value(author, Variable("speech.position", d.target[1])))
            for d in differences(author, case)
            if d.target[0] == "speech" and d.target[2] == "start"
        )
        return len(differences(author, case)), moved

    return min(found, key=distance)


def moved_times(author: cases.Case | None, case: cases.Case) -> list[Variable]:
    out: list[Variable] = []
    pairs = _pairs(author, case) if author else [(None, j) for j in range(len(case["speeches"]))]
    for i, j in pairs:
        if j is None:
            continue
        theirs = case["speeches"][j]
        ours = author["speeches"][i] if author is not None and i is not None else None
        if ours is None or theirs["start_us"] != ours["start_us"]:
            out.append(Variable("speech.position", j))
        if (
            ours is None
            or theirs["end_us"] - theirs["start_us"] != ours["end_us"] - ours["start_us"]
        ):
            out.append(Variable("speech.end", j))
        if ours is None or theirs["stt_delay_us"] != ours["stt_delay_us"]:
            out.append(Variable("speech.stt_delay", j))
    declared = {(d["of"], d["nth"]): d["us"] for d in (author["delays"] if author else [])}
    out += [
        Variable(d["of"], d["nth"])
        for d in case["delays"]
        if declared.get((d["of"], d["nth"])) != d["us"]
    ]
    if case["hangup_us"] is not None and (
        author is None or author["hangup_us"] != case["hangup_us"]
    ):
        out.append(Variable(cases.HANGUP, 0))
    waits = {
        f["nth"]: f["us"]
        for f in (author["faults"] if author else [])
        if f["of"].startswith("backend.")
    }
    out += [
        Variable(cases.WAIT, f["nth"])
        for f in case["faults"]
        if f["of"].startswith("backend.") and f["us"] is not None and waits.get(f["nth"]) != f["us"]
    ]
    return out


__all__ = ["Difference", "applied", "differences", "moved_times", "nearest"]
