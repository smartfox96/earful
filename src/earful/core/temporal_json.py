"""Read the closed set of declarative temporal operators stored in a bundle."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from . import temporal as t
from .temporal_trace import Formula, declarative

# Each constructor accepts exactly its declared keyword arguments. Formula children
# are decoded recursively before the constructor checks for missing or extra fields.
_OPERATORS: dict[str, tuple[Callable[..., Formula], tuple[str, ...]]] = {
    "event": (t.event, ()),
    "tool_call": (t.tool_call, ()),
    "effect_committed": (t.effect_committed, ()),
    "user_speech": (t.user_speech, ()),
    "model_call": (t.model_call, ()),
    "sink_audible": (t.sink_audible, ()),
    "agent_state": (t.agent_state, ()),
    "word_played": (t.word_played, ()),
    "not": (lambda inner: ~inner, ("inner",)),
    "and": (lambda left, right: left & right, ("left", "right")),
    "or": (lambda left, right: left | right, ("left", "right")),
    "implies": (lambda trigger, consequent: trigger >> consequent, ("trigger", "consequent")),
    "always": (t._Always, ("inner",)),
    "eventually": (t._Eventually, ("target",)),
    "within": (t.within, ("target",)),
    "previously": (t._Previously, ("past",)),
    "before": (t.before, ("first", "second")),
    "holds_until": (t.holds_until, ("state", "release")),
}


def read_formula(data: dict[str, Any]) -> Formula:
    if (
        not isinstance(data, dict)
        or not isinstance(op := data.get("op"), str)
        or op not in _OPERATORS
    ):
        raise ValueError(f"unknown or missing formula op in {data!r}")
    make, children = _OPERATORS[op]
    args = dict(data)
    del args["op"]
    try:
        for key in children:
            args[key] = read_formula(args[key])
        matchers = {}
        if op in ("event", "tool_call", "effect_committed"):
            matchers = args.pop("matchers", {})
            if not isinstance(matchers, dict) or not declarative(matchers):
                raise ValueError("expected declarative matchers")
            allowed = {
                "event": {"kind"},
                "tool_call": {"name", "phase"},
                "effect_committed": {"intent"},
            }
            if op == "event" and "kind" not in args:
                raise ValueError("event needs a kind")
            if args.keys() - allowed[op]:
                raise ValueError("unexpected selector argument")
        for key, value in args.items():
            if key in children:
                continue
            if key in ("index", "call"):
                valid = value is None or type(value) is int
            elif key == "bound_s":
                valid = type(value) in (float, int) and math.isfinite(value) and value >= 0
            elif key == "must_release":
                valid = type(value) is bool
            elif key == "phase":
                phases = {
                    "user_speech": ("final", "vad_start", "vad_end"),
                    "model_call": (None, "request", "response"),
                    "tool_call": ("called", "returned", "raised", "cancelled"),
                }
                valid = value in phases.get(op, ())
            else:
                valid = isinstance(value, str) or (
                    value is None and key != "kind" and op != "agent_state"
                )
            if not valid:
                raise ValueError(f"invalid {key}")
        return make(**args, **matchers)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid {op} formula: {exc}") from exc
