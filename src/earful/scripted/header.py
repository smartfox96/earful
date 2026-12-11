"""The declarations common to every run.start scenario."""

from __future__ import annotations

from collections.abc import Iterable
from types import ModuleType
from typing import Any

from ..core.backend import Effect
from ..core.timebase import to_us
from .case import Case, declared_intents, encode_fault


def _target_label(target: tuple[Any, str] | str) -> str:
    if isinstance(target, str):
        return target
    owner, attr = target
    if isinstance(owner, type):
        return f"{owner.__module__}:{owner.__qualname__}.{attr}"
    if isinstance(owner, ModuleType):
        return f"{owner.__name__}:{attr}"
    cls = type(owner)
    return f"{cls.__module__}:{cls.__qualname__}.{attr}"


def declarations(
    case: Case, witnessed: Iterable[str], effects: dict[str, Effect]
) -> dict[str, Any]:
    intents = declared_intents(
        case.intents, effects, case.timed_speeches, case.contracts, case.http
    )
    header: dict[str, Any] = {
        "speeches": [
            {
                "speech": i,
                "start_us": sp.start_us,
                "end_us": sp.end_us,
                "transcript": sp.transcript,
                "stt_delay_us": sp.stt_delay_us,
                "expects_reply": sp.owes_reply,
                "backchannel": sp.backchannel,
                "retires": list(sp.retires),
            }
            for i, sp in enumerate(sorted(case.timed_speeches, key=lambda sp: sp.start))
        ],
        "hangup_us": None if case.hangup is None else to_us(case.hangup),
        "intents": [
            {"intent": it.intent, "tools": list(it.tools), "authorized": it.authorized}
            for it in intents
        ],
        "witnessed_tools": sorted(witnessed),
        "delays": [
            {"of": delay.of, "nth": delay.nth, "us": to_us(delay.seconds)}
            for delay in sorted(case.delays, key=lambda d: (d.of, d.nth))
        ],
        "faults": [
            encode_fault(fault) for fault in sorted(case.faults, key=lambda f: (f.of, f.nth))
        ],
    }
    if effects:
        header["effects"] = [
            {
                "tool": tool,
                "intent": declared.intent,
                **(
                    {
                        "replaces_body": False,
                        **(
                            {"target": _target_label(declared.target)}
                            if declared.target is not None
                            else {}
                        ),
                    }
                    if declared.target is not None or declared.run_body
                    else {}
                ),
            }
            for tool, declared in sorted(effects.items())
        ]
    if not case.context_policy.is_default():
        header["context_policy"] = case.context_policy.to_json()
    return header
