"""Composable predicates over ledger events and trace state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from .temporal_view import _WORD_EVENT, Event, Trace


def declarative(value: Any) -> bool:
    if callable(value):
        return False
    if isinstance(value, (list, tuple)):
        return all(declarative(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and declarative(v) for k, v in value.items())
    return value is None or isinstance(value, (bool, int, float, str))


def _json_value(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_value(value[k]) for k in sorted(value)}
    return value


def _match_value(actual: Any, expected: Any) -> bool:
    if callable(expected):
        return bool(expected(actual))
    if isinstance(expected, (list, dict)) and declarative(actual):
        actual = _json_value(actual)
    return bool(actual == expected)


@dataclass(frozen=True)
class Witness:
    """Result of evaluating a formula at one trace index."""

    ok: bool
    seqs: tuple[int, ...] = ()
    detail: str = ""
    delta_us: int | None = None


class Formula:
    """Base class for composable temporal trace formulas."""

    def eval_at(self, trace: Trace, index: int) -> Witness:
        raise NotImplementedError

    def check(self, trace: Trace) -> list[Witness]:
        """Evaluate at trace start (index 0) and return any failure witnesses."""
        if not len(trace):
            return []
        result = self.eval_at(trace, 0)
        return [] if result.ok else [result]

    def describe(self) -> str:
        return type(self).__name__

    def to_json(self) -> dict[str, Any]:
        raise ValueError("this formula has no declarative representation")

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Formula:
        from .temporal_json import read_formula

        return read_formula(data)

    def __and__(self, other: Formula) -> Formula:
        return _And(self, other)

    def __or__(self, other: Formula) -> Formula:
        return _Or(self, other)

    def __invert__(self) -> Formula:
        return _Not(self)

    def __rshift__(self, other: Formula) -> Formula:
        return _Implies(self, other)


class _PredicateFormula(Formula):
    def __init__(
        self, label: str, fn: Callable[[Trace, int], bool], *, spec: dict[str, Any] | None = None
    ) -> None:
        self._label = label
        self._fn = fn
        self._spec = spec if declarative(spec) else None

    def to_json(self) -> dict[str, Any]:
        if self._spec is None:
            raise ValueError(
                "cannot freeze expectation with a Python callable matcher into earful.bundle/1; "
                "use declarative matchers"
            )
        return {key: _json_value(value) for key, value in self._spec.items()}

    def describe(self) -> str:
        return self._label

    def eval_at(self, trace: Trace, index: int) -> Witness:
        if self._fn(trace, index):
            return Witness(True, (trace.seqs[index],))
        return Witness(
            False,
            (trace.seqs[index],),
            f"{self._label} did not hold at seq {trace.seqs[index]} (t={trace.times[index]} us)",
        )


class _Not(Formula):
    def __init__(self, inner: Formula) -> None:
        self.inner = inner

    def to_json(self) -> dict[str, Any]:
        return {"op": "not", "inner": self.inner.to_json()}

    def describe(self) -> str:
        return f"~({self.inner.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        res = self.inner.eval_at(trace, index)
        if not res.ok:
            return Witness(True, (trace.seqs[index],))
        return Witness(
            False,
            res.seqs or (trace.seqs[index],),
            f"{self.inner.describe()} unexpectedly held at seq {trace.seqs[index]} "
            f"(t={trace.times[index]} us)",
        )


class _And(Formula):
    def __init__(self, left: Formula, right: Formula) -> None:
        self.left, self.right = left, right

    def to_json(self) -> dict[str, Any]:
        return {"op": "and", "left": self.left.to_json(), "right": self.right.to_json()}

    def describe(self) -> str:
        return f"({self.left.describe()} & {self.right.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        lhs = self.left.eval_at(trace, index)
        if not lhs.ok:
            return lhs
        return self.right.eval_at(trace, index)


class _Or(Formula):
    def __init__(self, left: Formula, right: Formula) -> None:
        self.left, self.right = left, right

    def to_json(self) -> dict[str, Any]:
        return {"op": "or", "left": self.left.to_json(), "right": self.right.to_json()}

    def describe(self) -> str:
        return f"({self.left.describe()} | {self.right.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        lhs = self.left.eval_at(trace, index)
        if lhs.ok:
            return lhs
        rhs = self.right.eval_at(trace, index)
        if rhs.ok:
            return rhs
        return Witness(
            False,
            tuple(dict.fromkeys((*lhs.seqs, *rhs.seqs))),
            f"neither {self.left.describe()} nor {self.right.describe()} held at "
            f"seq {trace.seqs[index]} (t={trace.times[index]} us)",
            delta_us=rhs.delta_us if rhs.delta_us is not None else lhs.delta_us,
        )


class _Implies(Formula):
    def __init__(self, trigger: Formula, consequent: Formula) -> None:
        self.trigger, self.consequent = trigger, consequent

    def to_json(self) -> dict[str, Any]:
        return {
            "op": "implies",
            "trigger": self.trigger.to_json(),
            "consequent": self.consequent.to_json(),
        }

    def describe(self) -> str:
        return f"({self.trigger.describe()} >> {self.consequent.describe()})"

    def eval_at(self, trace: Trace, index: int) -> Witness:
        if not self.trigger.eval_at(trace, index).ok:
            return Witness(True)
        res = self.consequent.eval_at(trace, index)
        if res.ok:
            return res
        seq = trace.seqs[index]
        seqs = tuple(dict.fromkeys((seq, *res.seqs)))
        return Witness(
            False,
            seqs,
            f"after {self.trigger.describe()} at seq {seq} (t={trace.times[index]} us): "
            f"{res.detail}",
            delta_us=res.delta_us,
        )


def event(kind: str, **matchers: Any) -> Formula:
    """Match ledger events with ``kind`` and matching data (or top-level) fields."""
    if declarative(matchers):
        matchers = _json_value(matchers)
    desc = (
        f"event({kind!r}"
        + (", " + ", ".join(f"{k}={v!r}" for k, v in matchers.items()) if matchers else "")
        + ")"
    )

    def _pred(trace: Trace, idx: int) -> bool:
        e = trace.events[idx]
        if e["kind"] != kind:
            return False
        data = e["data"]
        for key, expected in matchers.items():
            actual = data[key] if key in data else e.get(key)
            if not _match_value(actual, expected):
                return False
        return True

    return _PredicateFormula(desc, _pred, spec={"op": "event", "kind": kind, "matchers": matchers})


def user_speech(
    index: int | None = None,
    *,
    transcript: str | Callable[[str], bool] | None = None,
    phase: Literal["vad_start", "vad_end", "final"] = "final",
) -> Formula:
    """Match a scripted user speech event (default: ``user.transcript_final``)."""
    kind = {
        "vad_start": "user.vad_start",
        "vad_end": "user.vad_end",
        "final": "user.transcript_final",
    }[phase]

    def _pred(trace: Trace, idx: int) -> bool:
        e = trace.events[idx]
        if e["kind"] != kind:
            return False
        data = e["data"]
        if index is not None and data.get("speech") != index:
            return False
        if transcript is not None:
            text = data.get("text", "")
            if callable(transcript):
                if not transcript(text):
                    return False
            elif transcript.lower() not in text.lower():
                return False
        return True

    parts = [f"phase={phase!r}"]
    if index is not None:
        parts.insert(0, f"index={index!r}")
    if transcript is not None:
        parts.append(f"transcript={transcript!r}")
    return _PredicateFormula(
        f"user_speech({', '.join(parts)})",
        _pred,
        spec={"op": "user_speech", "index": index, "phase": phase, "transcript": transcript},
    )


def model_call(
    call: int | None = None,
    *,
    agent: str | None = None,
    phase: Literal["request", "response"] | None = None,
    text: str | Callable[[str], bool] | None = None,
) -> Formula:
    """Match an ``llm.request`` or ``llm.response`` event."""
    effective_phase: Literal["request", "response"] = (
        phase if phase is not None else ("response" if text is not None else "request")
    )
    kind = "llm.request" if effective_phase == "request" else "llm.response"

    def _pred(trace: Trace, idx: int) -> bool:
        e = trace.events[idx]
        if e["kind"] != kind:
            return False
        data = e["data"]
        if call is not None and data.get("call") != call:
            return False
        if agent is not None:
            actual_agent = (
                data.get("agent")
                if "agent" in data
                else trace.call_agent.get(int(data["call"]))
                if "call" in data
                else None
            )
            if actual_agent != agent:
                return False
        if text is not None:
            got = data.get("text", "")
            if callable(text):
                if not text(got):
                    return False
            elif text.lower() not in got.lower():
                return False
        return True

    parts = [f"phase={effective_phase!r}"]
    if call is not None:
        parts.insert(0, f"call={call!r}")
    if agent is not None:
        parts.append(f"agent={agent!r}")
    if text is not None:
        parts.append(f"text={text!r}")
    return _PredicateFormula(
        f"model_call({', '.join(parts)})",
        _pred,
        spec={"op": "model_call", "call": call, "phase": phase, "agent": agent, "text": text},
    )


def tool_call(
    name: str | None = None,
    *,
    phase: Literal["called", "returned", "raised", "cancelled"] = "called",
    **matchers: Any,
) -> Formula:
    """Match a ``tool.<phase>`` event."""
    kind = f"tool.{phase}"
    extra = {**({"name": name} if name is not None else {}), **matchers}
    return event(kind, **extra)


def effect_committed(intent: str | None = None, **matchers: Any) -> Formula:
    """Match an ``effect.committed`` event, optionally filtered by ``intent``."""
    extra = {**({"intent": intent} if intent is not None else {}), **matchers}
    return event("effect.committed", **extra)


def word_played(
    claim: str | None = None,
    *,
    text: str | Callable[[str], bool] | None = None,
) -> Formula:
    """Match at the exact completion time of the word finishing a ``claim`` or ``text``."""

    def _matches_text(value: str) -> bool:
        assert text is not None
        if callable(text):
            return bool(text(value))
        return text.lower() in value.lower()

    def _pred(trace: Trace, idx: int) -> bool:
        e = trace.events[idx]
        if claim is None and text is None:
            return bool(e["kind"] == "playout.started")
        if e["kind"] != _WORD_EVENT:
            return False
        if claim is not None and claim not in trace.claim_plays.get(idx, ()):
            return False
        if text is not None:
            prev_prefix, curr_prefix = trace.word_prefix.get(idx, ("", ""))
            if not _matches_text(curr_prefix) or _matches_text(prev_prefix):
                return False
        return True

    parts = []
    if claim is not None:
        parts.append(f"claim={claim!r}")
    if text is not None:
        parts.append(f"text={text!r}")
    label = f"word_played({', '.join(parts)})" if parts else "word_played()"
    return _PredicateFormula(label, _pred, spec={"op": "word_played", "claim": claim, "text": text})


def sink_audible() -> Formula:
    """State predicate holding whenever audio playout is actively audible at the sink."""
    return _PredicateFormula(
        "sink_audible()", lambda trace, idx: trace.audible[idx], spec={"op": "sink_audible"}
    )


def agent_state(name: str) -> Formula:
    """State predicate holding whenever the framework's agent state equals ``name``."""
    return _PredicateFormula(
        f"agent_state({name!r})",
        lambda trace, idx: trace.agent_states[idx] == name,
        spec={"op": "agent_state", "name": name},
    )


__all__ = [
    "Event",
    "Formula",
    "Trace",
    "Witness",
    "agent_state",
    "effect_committed",
    "event",
    "model_call",
    "sink_audible",
    "tool_call",
    "user_speech",
    "word_played",
]
