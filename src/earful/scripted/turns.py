"""Place relative user turns using the preceding conversation on the virtual clock."""

from __future__ import annotations

from collections.abc import Callable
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
_cache: dict[tuple[str, str, int], tuple[UserSpeech, ...]] = {}


def resolve_turns(
    case: CaseT,
    seed: int,
    prefix_run: Callable[[CaseT, int], list[dict[str, Any]]],
    reference: str | None = None,
) -> CaseT:
    if not any(isinstance(s, Turn) for s in case.speeches):
        return case
    from .scenario import INLINE, fingerprint

    case = replace(case)
    check_case(case)
    key = None
    if reference is not None and reference != INLINE:
        try:
            key = (reference, fingerprint(reference), seed)
        except CaseRefused:
            pass  # A description can name code that is unavailable in this process.
        if key is not None and key in _cache:
            case = replace(case, speeches=list(_cache[key]))
            check_case(case)
            return case
    silence = float(getattr(case, "vad_min_silence", getattr(case, "vad_stop_secs", 0.5)))
    resolved: list[UserSpeech] = []
    for item in case.speeches:
        if isinstance(item, UserSpeech):
            resolved.append(item)
            continue
        prefix = replace(case, speeches=list(resolved), hangup=None, delays=[], faults=[])
        events = prefix_run(prefix, seed)
        origin = next((e["t_us"] for e in events if e["kind"] == "user.origin"), 0)
        last = max((e["t_us"] for e in events if e["kind"] in _ACTIVE), default=origin)
        start = to_seconds(max(0, last - origin)) + item.gap
        if item.barge_in is not None:
            after = origin + resolved[-1].start_us if resolved else 0
            onset = next(
                (
                    e["t_us"]
                    for e in events
                    if e["kind"] == "playout.started" and e["t_us"] >= after
                ),
                None,
            )
            if onset is not None:
                start = to_seconds(max(0, onset - origin)) + item.barge_in
            elif not resolved:
                raise ValueError(
                    "Turn 0 sets barge_in, but the agent did not speak before the first user turn"
                )
        if resolved:
            start = max(start, max(s.end for s in resolved) + silence + 0.05)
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
    if key is not None:
        _cache[key] = tuple(resolved)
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
