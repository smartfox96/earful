"""Precomputed trace view, formula base class, and ledger event/state selectors."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Event = dict[str, Any]


def _match_value(actual: Any, expected: Any) -> bool:
    if callable(expected):
        return bool(expected(actual))
    return bool(actual == expected)


_WORD_EVENT = "__word_played__"


class Trace:
    """Precomputed O(N log N) view of a ledger with exact per-word completion points."""

    def __init__(self, events: Sequence[Event]) -> None:
        raw_events = tuple(events)
        self.agent_states: list[str | None] = []
        self.audible: list[bool] = []
        self.claim_plays: dict[int, set[str]] = {}
        self.word_prefix: dict[int, tuple[str, str]] = {}  # idx -> (prev_prefix, curr_prefix)
        self.call_agent: dict[int, str | None] = {}
        self._index_cache: dict[int, list[int]] = {}

        claims_by_call: dict[int, list[tuple[str, int, int]]] = {}
        stamps_by_call: dict[int, list[tuple[int, list[int]]]] = {}
        stamp_to_word: dict[int, str] = {}
        for e in raw_events:
            kind, data = e["kind"], e["data"]
            if kind == "llm.request":
                self.call_agent[int(data["call"])] = data.get("agent")
            elif kind == "llm.response":
                call = data["call"]
                claims = data.get("claims") or ()
                if claims:
                    claims_by_call[call] = [
                        (c["intent"], int(c["first_word"]), int(c["last_word"])) for c in claims
                    ]
            elif kind == "tts.synthesized":
                stamps = [int(s) for s in data.get("stamps", ())]
                words = list(data.get("words") or str(data.get("text", "")).split())
                for stamp, word in zip(stamps, words, strict=False):
                    stamp_to_word[stamp] = str(word)
                if data.get("call") is not None:
                    stamps_by_call.setdefault(int(data["call"]), []).append(
                        (int(data["part"]), stamps)
                    )

        stamp_to_intents: dict[int, set[str]] = {}
        for call, claim_list in claims_by_call.items():
            parts = sorted(stamps_by_call.get(call, ()))
            ordered_stamps = [stamp for _part, stamps in parts for stamp in stamps]
            for intent, _first, last in claim_list:
                if 0 <= last < len(ordered_stamps):
                    stamp_to_intents.setdefault(ordered_stamps[last], set()).add(intent)

        # Build timeline merging real ledger events with per-word playout completion points
        # at their exact words_completed_us[pos] timestamps.
        entries: list[
            tuple[tuple[int, int, int, int], Event, set[str], tuple[str, str] | None]
        ] = []
        for e in raw_events:
            kind, data = e["kind"], e["data"]
            t_us, seq = int(e["t_us"]), int(e["seq"])
            if kind == "playout.finished":
                words_played = [int(s) for s in data.get("words_played", ())]
                completed = [int(t) for t in data.get("words_completed_us", ())]
                fallback_words = str(data.get("text_played", "")).split()
                if words_played:
                    prev_prefix = ""
                    built: list[str] = []
                    for pos, stamp in enumerate(words_played):
                        w_t = completed[pos] if pos < len(completed) else t_us
                        word_text = stamp_to_word.get(
                            stamp, fallback_words[pos] if pos < len(fallback_words) else ""
                        )
                        if word_text:
                            built.append(word_text)
                        curr_prefix = " ".join(built)
                        intents = set(stamp_to_intents.get(stamp, ()))
                        synth: Event = {
                            "seq": seq,
                            "t_us": w_t,
                            "source": e.get("source", "sink"),
                            "kind": _WORD_EVENT,
                            "data": {"stamp": stamp, "word": word_text, "text_played": curr_prefix},
                        }
                        entries.append(
                            ((w_t, seq, 0, pos), synth, intents, (prev_prefix, curr_prefix))
                        )
                        prev_prefix = curr_prefix
                elif data.get("text_played"):
                    text_played = str(data["text_played"])
                    synth = {
                        "seq": seq,
                        "t_us": t_us,
                        "source": e.get("source", "sink"),
                        "kind": _WORD_EVENT,
                        "data": {"stamp": None, "word": text_played, "text_played": text_played},
                    }
                    entries.append(((t_us, seq, 0, 0), synth, set(), ("", text_played)))
                entries.append(((t_us, seq, 1, 0), e, set(), None))
            else:
                entries.append(((t_us, seq, 1, 0), e, set(), None))

        entries.sort(key=lambda item: item[0])

        timeline: list[Event] = []
        self.times: list[int] = []
        self.seqs: list[int] = []
        state: str | None = None
        active_segments: set[int] = set()
        paused_segments: set[int] = set()

        for idx, (_key, e, intents, prefixes) in enumerate(entries):
            timeline.append(e)
            self.times.append(int(e["t_us"]))
            self.seqs.append(int(e["seq"]))
            kind, data = e["kind"], e["data"]
            if kind == _WORD_EVENT:
                if intents:
                    self.claim_plays[idx] = intents
                if prefixes is not None:
                    self.word_prefix[idx] = prefixes
            elif kind == "fw.agent_state_changed":
                new = data.get("new")
                state = new if isinstance(new, str) else state
            elif kind == "fw.bot_started_speaking":
                state = "speaking"
            elif kind == "fw.bot_stopped_speaking":
                state = "listening"
            elif kind == "playout.started":
                seg = int(data["segment"])
                active_segments.add(seg)
                paused_segments.discard(seg)
            elif kind == "playout.paused":
                paused_segments.add(int(data["segment"]))
            elif kind == "playout.resumed":
                paused_segments.discard(int(data["segment"]))
            elif kind == "playout.finished":
                seg = int(data["segment"])
                active_segments.discard(seg)
                paused_segments.discard(seg)
            self.agent_states.append(state)
            self.audible.append(bool(active_segments - paused_segments))

        self.events: tuple[Event, ...] = tuple(timeline)

    def __len__(self) -> int:
        return len(self.events)

    def matches(self, formula: Formula) -> list[int]:
        """Sorted indices where ``formula`` holds (cached per formula object for this trace)."""
        key = id(formula)
        found = self._index_cache.get(key)
        if found is None:
            found = [i for i in range(len(self.events)) if formula.eval_at(self, i).ok]
            self._index_cache[key] = found
        return found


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

    def __and__(self, other: Formula) -> Formula:
        return _And(self, other)

    def __or__(self, other: Formula) -> Formula:
        return _Or(self, other)

    def __invert__(self) -> Formula:
        return _Not(self)

    def __rshift__(self, other: Formula) -> Formula:
        return _Implies(self, other)


class _PredicateFormula(Formula):
    def __init__(self, label: str, fn: Callable[[Trace, int], bool]) -> None:
        self._label = label
        self._fn = fn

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

    return _PredicateFormula(desc, _pred)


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
    return _PredicateFormula(f"user_speech({', '.join(parts)})", _pred)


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
    return _PredicateFormula(f"model_call({', '.join(parts)})", _pred)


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
    return _PredicateFormula(label, _pred)


def sink_audible() -> Formula:
    """State predicate holding whenever audio playout is actively audible at the sink."""
    return _PredicateFormula("sink_audible()", lambda trace, idx: trace.audible[idx])


def agent_state(name: str) -> Formula:
    """State predicate holding whenever the framework's agent state equals ``name``."""
    return _PredicateFormula(
        f"agent_state({name!r})", lambda trace, idx: trace.agent_states[idx] == name
    )
