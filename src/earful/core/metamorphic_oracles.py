"""Metamorphic divergence checks and sub-threshold noise placement constraints."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from . import case as cases
from .checker import FAIL, check
from .checker.records import plain
from .checker.view import View
from .ledger import normalize_payload, value_key
from .search import Event
from .unicode import has_transcript


def _committed_effects(events: list[Event]) -> Counter[tuple[str, str]]:
    req = {
        e["data"]["request"]: (
            e["data"]["intent"],
            value_key(normalize_payload(e["data"]["payload"])),
        )
        for e in events
        if e["kind"] == "effect.requested"
    }
    counts: Counter[tuple[str, str]] = Counter()
    for e in events:
        if e["kind"] == "effect.committed":
            info = req.get(e["data"]["request"], (e["data"]["intent"], ""))
            counts[info] += 1
    return counts


def _spoken_segments(events: list[Event]) -> list[str]:
    if events and events[0].get("kind") == "run.start":
        return [
            plain(seg.text_played)
            for seg in View(events).heard_segments()
            if seg.audible and plain(seg.text_played)
        ]
    out = []
    for e in events:
        if e["kind"] == "playout.finished" and e["data"].get("audible"):
            text = plain(e["data"].get("text_played", ""))
            if text:
                out.append(text)
    return out


def _tool_outcomes(events: list[Event]) -> dict[str, Counter[str]]:
    names = {e["data"]["tool"]: e["data"]["name"] for e in events if e["kind"] == "tool.called"}
    out: dict[str, Counter[str]] = {}
    for e in events:
        if e["kind"] in ("tool.returned", "tool.raised", "tool.cancelled"):
            name = names.get(e["data"]["tool"], str(e["data"]["tool"]))
            out.setdefault(name, Counter())[e["kind"]] += 1
    return out


def noise_diverges(base: list[Event], noisy: list[Event]) -> list[str]:
    """Why ``noisy`` diverges from ``base`` under sub-threshold wordless noise, if at all."""
    reasons: list[str] = []
    base_stalled = bool(base[-1]["data"].get("stalled"))
    noisy_stalled = bool(noisy[-1]["data"].get("stalled"))
    if noisy_stalled and not base_stalled:
        reasons.append("pipeline/session stalled under sub-threshold noise")
    base_pauses = sum(e["kind"] == "playout.paused" for e in base)
    noisy_pauses = sum(e["kind"] == "playout.paused" for e in noisy)
    if noisy_pauses > base_pauses:
        reasons.append(
            f"sub-threshold noise paused playout ({noisy_pauses} vs {base_pauses} baseline)"
        )
    base_fx, noisy_fx = _committed_effects(base), _committed_effects(noisy)
    if base_fx != noisy_fx:
        reasons.append(
            f"committed backend effects diverged: {dict(noisy_fx)} vs baseline {dict(base_fx)}"
        )
    base_tools, noisy_tools = _tool_outcomes(base), _tool_outcomes(noisy)
    for name, counts in noisy_tools.items():
        base_cancelled = base_tools.get(name, Counter()).get("tool.cancelled", 0)
        if counts.get("tool.cancelled", 0) > base_cancelled:
            reasons.append(f"tool {name!r} was cancelled by sub-threshold noise")
    base_outcomes, noisy_outcomes = check(base).outcomes(), check(noisy).outcomes()
    for contract, outcome in sorted(noisy_outcomes.items()):
        if outcome == FAIL and base_outcomes.get(contract) != FAIL:
            reasons.append(f"{contract} failed under sub-threshold noise")
    base_spoken, noisy_spoken = _spoken_segments(base), _spoken_segments(noisy)
    if base_spoken != noisy_spoken:
        reasons.append(
            f"spoken replies diverged under sub-threshold noise: "
            f"{noisy_spoken!r} vs baseline {base_spoken!r}"
        )
    return reasons


def retry_diverges(base: list[Event], retried: list[Event]) -> list[str]:
    """Why a keyed timeout retry run diverges from ``base`` in committed effects."""
    base_fx, retried_fx = _committed_effects(base), _committed_effects(retried)
    if base_fx != retried_fx:
        return [
            (
                f"committed effects diverged under keyed timeout: "
                f"{dict(retried_fx)} vs baseline {dict(base_fx)}"
            )
        ]
    return []


def noise_separated(
    speeches: Sequence[dict[str, Any]],
    start_us: int,
    end_us: int,
    min_silence_us: int,
    *,
    skip_index: int | None = None,
) -> bool:
    """Whether ``[start_us, end_us]`` stays at least ``min_silence_us`` clear of other speeches."""
    for idx, sp in enumerate(speeches):
        if idx == skip_index:
            continue
        if not (
            sp["end_us"] + min_silence_us <= start_us or end_us + min_silence_us <= sp["start_us"]
        ):
            return False
    return True


def valid_noise_variant(candidate: cases.Case, base_events: list[Event]) -> bool:
    """Whether ``candidate`` retains at least one sub-threshold, VAD-isolated wordless noise."""
    header = base_events[0]["data"]["scenario"]
    min_int = header["session"].get("min_interruption_duration_us")
    if min_int is None:
        min_int = 500_000
    min_silence = int(header["providers"]["vad"].get("min_silence_us", 0))
    speeches = candidate["speeches"]
    noise_indices = [i for i, s in enumerate(speeches) if not has_transcript(s["transcript"])]
    if not noise_indices:
        return False
    for idx in noise_indices:
        s = speeches[idx]
        dur = int(s["end_us"]) - int(s["start_us"])
        if not (0 < dur < min_int):
            return False
        if not noise_separated(
            speeches, int(s["start_us"]), int(s["end_us"]), min_silence, skip_index=idx
        ):
            return False
    return True


__all__ = [
    "noise_diverges",
    "noise_separated",
    "retry_diverges",
    "valid_noise_variant",
]
