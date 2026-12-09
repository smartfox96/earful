"""Place relative user turns using the preceding conversation on the virtual clock."""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar

from ..core.search import CaseRefused
from ..core.timebase import to_seconds
from .case import Case, check_case
from .cassette import CassetteRecorder, Claims, RecordedModel, openai_chat_completer
from .model import Reply
from .world import Turn, UserSpeech

CaseT = TypeVar("CaseT", bound=Case)


class TurnCache:
    """Scoped cache of resolved relative turns for one ``explore`` or ``keep`` call."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, int], tuple[UserSpeech, ...]] = {}

    def get(self, key: tuple[str, str, int]) -> tuple[UserSpeech, ...] | None:
        return self._entries.get(key)

    def put(self, key: tuple[str, str, int], speeches: tuple[UserSpeech, ...]) -> None:
        self._entries[key] = speeches


_ACTIVE_CACHE: contextvars.ContextVar[TurnCache | None] = contextvars.ContextVar(
    "earful_turn_cache", default=None
)
_ACTIVE = {
    "playout.finished",
    "llm.response",
    "tool.returned",
    "tool.raised",
    "effect.committed",
    "effect.failed",
    "user.transcript_final",
    "user.vad_end",
}


@contextlib.contextmanager
def turn_cache(store: TurnCache | None = None) -> Iterator[TurnCache]:
    """Scope relative turn-placement caching to a single ``explore`` or ``keep`` call."""
    active = store if store is not None else TurnCache()
    token = _ACTIVE_CACHE.set(active)
    try:
        yield active
    finally:
        _ACTIVE_CACHE.reset(token)


def _barge_in_onset(events: list[dict[str, Any]], cutoff: int) -> int | None:
    """Start time of the reply under way at ``cutoff``, or the first reply after it."""
    finished_by_cutoff = {
        e["data"].get("segment")
        for e in events
        if e["kind"] == "playout.finished" and e["t_us"] <= cutoff
    }
    ongoing = [
        e["t_us"]
        for e in events
        if e["kind"] == "playout.started"
        and e["t_us"] <= cutoff
        and e["data"].get("segment") not in finished_by_cutoff
    ]
    if ongoing:
        return ongoing[-1]
    return next(
        (e["t_us"] for e in events if e["kind"] == "playout.started" and e["t_us"] >= cutoff),
        None,
    )


def resolve_turns(
    case: CaseT,
    seed: int,
    prefix_run: Callable[[CaseT, int], list[dict[str, Any]]],
    reference: str | None = None,
    *,
    cache: TurnCache | None = None,
) -> CaseT:
    if not any(isinstance(s, Turn) for s in case.speeches):
        return case
    from .scenario import INLINE, fingerprint

    case = replace(case)
    check_case(case)
    active_cache = cache if cache is not None else _ACTIVE_CACHE.get()
    key = None
    if active_cache is not None and reference is not None and reference != INLINE:
        try:
            key = (reference, fingerprint(reference), seed)
        except CaseRefused:
            pass  # A description can name code that is unavailable in this process.
        if key is not None and (cached := active_cache.get(key)) is not None:
            case = replace(case, speeches=list(cached))
            check_case(case)
            return case
    silence = float(getattr(case, "vad_min_silence", getattr(case, "vad_stop_secs", 0.5)))
    resolved: list[UserSpeech] = []
    for index, item in enumerate(case.speeches):
        if isinstance(item, UserSpeech):
            resolved.append(item)
            continue
        prefix = replace(case, speeches=list(resolved), hangup=None, delays=[], faults=[])
        events = prefix_run(prefix, seed)
        origin = next((e["t_us"] for e in events if e["kind"] == "user.origin"), 0)
        last = max((e["t_us"] for e in events if e["kind"] in _ACTIVE), default=origin)
        start = to_seconds(max(0, last - origin)) + item.gap
        if item.barge_in is not None:
            cutoff = origin + max(s.end_us for s in resolved) if resolved else 0
            onset = _barge_in_onset(events, cutoff)
            if onset is None:
                if not resolved:
                    raise ValueError(
                        "Turn 0 sets barge_in, but the agent did not speak before the first "
                        "user turn"
                    )
                raise ValueError(
                    f"Turn {index} sets barge_in, but no agent reply is playing or follows "
                    "the preceding turns"
                )
            start = to_seconds(max(0, onset - origin)) + item.barge_in
        if resolved:
            min_start = max(s.end for s in resolved) + silence + 0.05
            if item.barge_in is not None and start < min_start:
                raise ValueError(
                    f"Turn {index} sets barge_in={item.barge_in:g} s, which lands at "
                    f"{start:.3f} s before the preceding turn's silence ends at {min_start:.3f} s"
                )
            start = max(start, min_start)
        start = round(start, 6)
        resolved.append(
            UserSpeech(
                start,
                round(start + item.resolved_duration, 6),
                item.transcript,
                item.stt_delay,
                item.expects_reply,
                item.backchannel,
                tuple(item.retires),
            )
        )
    case = replace(case, speeches=list(resolved))
    check_case(case)
    if active_cache is not None and key is not None:
        active_cache.put(key, tuple(resolved))
    return case


def record_case(
    case: CaseT,
    run: Callable[..., Any],
    seed: int,
    output: Path | str | None,
    model: str,
    base_url: str | None,
    api_key: str | None,
    completer: Callable[..., Reply] | None,
    claims: Claims | None,
) -> Path:
    if isinstance(case.policy, RecordedModel):
        if output is None:
            output = case.policy.path
        if claims is None:
            claims = case.policy.claims
    if output is None:
        output = Path(f"{case.name}.cassette.json")
    if completer is None:
        completer = openai_chat_completer(model, base_url=base_url, api_key=api_key)
    recorder = CassetteRecorder(completer, claims=claims, model_name=model)
    run(replace(case, policy=recorder), seed=seed)
    return recorder.save(output)
