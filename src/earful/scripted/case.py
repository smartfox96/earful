"""What a scenario declares in any framework: intents, delays and faults."""

from __future__ import annotations

import dataclasses
import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast, get_args

from ..core import case_rules as rules
from ..core.backend import BackendMode, Effect
from ..core.case import ALL_FAULT_KINDS
from ..core.checker.policy import parse_all
from ..core.context_policy import ContextPolicy
from ..core.timebase import seconds, to_us
from .http import HttpRoute, check_http_routes
from .model import Policy
from .parties.user import Turn, UserSpeech, check_transcript


class InvalidRun(RuntimeError):
    """The run finished but may not be used as evidence. ``result`` holds its ledger."""

    earful_mark = "harness_limit"

    def __init__(self, reasons: list[str], result: Any) -> None:
        super().__init__("run is invalid: " + "; ".join(reasons))
        self.reasons = reasons
        self.result = result


class WorkersUnavailable(RuntimeError):
    """Worker processes could not be started, or one died before it ran a case."""

    earful_mark = "harness_limit"


@dataclass(frozen=True)
class Intent:
    """A logical action the user wants done, carried out by the named tools."""

    intent: str
    tools: tuple[str, ...] = ()
    authorized: int = 1  # durable effects the scenario allows for this intent


DELAYS = ("llm.ttft", "llm.duration", "tts.ttfb", "backend.latency")


@dataclass(frozen=True)
class Delay:
    """A provider delay the scenario declares as data, in seconds.
    ``of`` is one of ``DELAYS``; ``nth`` is the occurrence, counted from 1."""

    of: str
    nth: int
    seconds: float


@dataclass(frozen=True)
class Fault:
    """A fault the scenario declares for backend write ``nth``, counted from 1.
    A ``backend.timeout`` write still commits; ``backend.error`` and ``backend.drop`` do not.
    On an HTTP route each fault is what a server does (docs/testing.md)."""

    of: str
    nth: int
    seconds: float | None = None  # how long the caller waits; not used by backend.error
    applied: bool = False  # backend.stall only: the server applies the write at read


@dataclass
class Application:
    """The application factory supplied by an adapter has the next positional field."""

    name: str


@dataclass
class Case(Application):
    """The scripted inputs shared by every adapter."""

    speeches: Sequence[UserSpeech | Turn] = field(default_factory=list)
    policy: Policy = field(default=None)  # type: ignore[assignment]
    intents: list[Intent] = field(default_factory=list)
    # Tool name -> the durable write a call of that tool makes, in place of its body.
    effects: dict[str, Effect] = field(default_factory=dict)
    contracts: dict[str, dict[str, Any]] = field(default_factory=dict)  # id -> policy values
    delays: list[Delay] = field(default_factory=list)
    faults: list[Fault] = field(default_factory=list)
    # When the user hangs up, in seconds from the origin. No speech may end after it.
    hangup: float | None = None
    backend_mode: BackendMode = "plain"
    seconds_per_letter: float = 0.06  # the scripted voice: a five-letter word takes 0.3 s
    tts_ttfb: float = 0.2
    tts_synthesis_rate: float = 2.0
    context_policy: ContextPolicy = field(default_factory=ContextPolicy)
    http: list[HttpRoute] = field(default_factory=list)
    allow_daemon_threads: bool = False
    allow_app_errors: Sequence[str] = ()

    @property
    def timed_speeches(self) -> list[UserSpeech]:
        """The concrete inputs after the adapter resolves relative turns."""
        return cast("list[UserSpeech]", self.speeches)


@dataclass
class DrainOptions:
    """How long the framework has to finish after the scripted input."""

    drain_delay: float = 5.0
    drain_timeout: float = 30.0


def app_error_patterns(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) and bool(item.strip()) for item in value
    ):
        raise ValueError("allow_app_errors must be a sequence of nonempty strings")
    return tuple(value)


def _check_sequence(name: str, items: object, allowed: type | tuple[type, ...], label: str) -> None:
    if isinstance(items, (str, bytes)) or not isinstance(items, (list, tuple)):
        raise ValueError(  # noqa: TRY004 - a refused case raises ValueError
            f"{name} must be a sequence of {label}, got {type(items).__name__}"
        )
    for item in items:
        if not isinstance(item, allowed):
            raise ValueError(  # noqa: TRY004 - a refused case raises ValueError
                f"{name} must contain {label}, got {type(item).__name__}"
            )


def check_case(case: Case) -> None:
    """Reject contradictory speeches, contracts and backend declarations."""
    if not callable(case.policy):
        raise ValueError(  # noqa: TRY004 - a refused case raises ValueError
            "policy must be callable (such as a ScriptedModel or function)"
        )
    if not isinstance(case.allow_daemon_threads, bool):
        raise ValueError("allow_daemon_threads must be a boolean")  # noqa: TRY004
    case.allow_app_errors = app_error_patterns(case.allow_app_errors)
    _check_sequence("speeches", case.speeches, (UserSpeech, Turn), "UserSpeech or Turn objects")
    _check_sequence("intents", case.intents, Intent, "Intent objects")
    _check_sequence("delays", case.delays, Delay, "Delay objects")
    _check_sequence("faults", case.faults, Fault, "Fault objects")
    _check_sequence("http", case.http, HttpRoute, "HttpRoute objects")
    if not isinstance(case.effects, dict) or not all(
        isinstance(k, str) and isinstance(v, Effect) for k, v in case.effects.items()
    ):
        raise ValueError("effects must map tool names (str) to Effect objects")
    if not isinstance(case.context_policy, ContextPolicy):
        raise ValueError(  # noqa: TRY004 - a refused case raises ValueError
            f"context_policy must be a ContextPolicy, got {type(case.context_policy).__name__}"
        )
    seconds("seconds_per_letter", case.seconds_per_letter)
    seconds("tts_ttfb", case.tts_ttfb)
    check_http_routes(case.http)
    parse_all(case.contracts)  # raises PolicyError, a ValueError, on anything undefined
    if (
        isinstance(case.tts_synthesis_rate, bool)
        or not isinstance(case.tts_synthesis_rate, (int, float))
        or not math.isfinite(case.tts_synthesis_rate)
        or case.tts_synthesis_rate <= 0
    ):
        raise ValueError("tts_synthesis_rate must be a finite positive number")
    for speech in case.speeches:
        if isinstance(speech, Turn):
            speech.check()
            continue
        for name in ("start", "end", "stt_delay"):
            seconds(name, getattr(speech, name))
        check_transcript(speech)
    for intent in case.intents:
        if not isinstance(intent.intent, str) or not intent.intent:
            raise ValueError("intent must be a nonempty name")
        if not isinstance(intent.tools, (list, tuple)) or not all(
            isinstance(name, str) for name in intent.tools
        ):
            raise ValueError("intent tools must be a sequence of tool names")
        if type(intent.authorized) is not int or intent.authorized < 0:
            raise ValueError("authorized must be a nonnegative integer")
    ordered = sorted((s for s in case.speeches if isinstance(s, UserSpeech)), key=lambda s: s.start)
    for speech in ordered:
        if rules.empty_speech(speech.start_us, speech.end_us):
            raise ValueError(
                f"the speech at {speech.start} s ends at {speech.end} s; a speech ends after "
                "it starts"
            )
    modes = get_args(BackendMode)
    if case.backend_mode not in modes:
        raise ValueError(f"unknown backend mode {case.backend_mode!r}; choose from {list(modes)}")
    for before, after in itertools.pairwise(ordered):
        if rules.overlaps(before.end, after.start):
            raise ValueError(f"the speeches at {before.start} s and {after.start} s overlap")
    seen: set[tuple[str, int]] = set()
    for delay in case.delays:
        seconds("delay.seconds", delay.seconds)
        if type(delay.nth) is not int:
            raise ValueError("delay.nth must be an integer")
        if delay.of not in DELAYS:
            raise ValueError(f"unknown delay {delay.of!r}; choose from {list(DELAYS)}")
        if delay.nth < 1 or delay.seconds < 0:
            raise ValueError(
                f"delay {delay.of} #{delay.nth}: nth counts from 1 and a delay cannot be negative"
            )
        if rules.repeated((delay.of, delay.nth), seen):
            raise ValueError(f"delay {delay.of} #{delay.nth} is declared more than once")
    faulted: set[tuple[str, int]] = set()
    for fault in case.faults:
        if fault.seconds is not None:
            seconds("fault.seconds", fault.seconds)
        if type(fault.nth) is not int:
            raise ValueError("fault.nth must be an integer")
        if fault.of not in ALL_FAULT_KINDS:
            raise ValueError(f"unknown fault {fault.of!r}; choose from {list(ALL_FAULT_KINDS)}")
        if fault.nth < 1:
            raise ValueError(f"fault {fault.of} #{fault.nth}: nth counts from 1")
        if not isinstance(fault.applied, bool) or (fault.applied and fault.of != "backend.stall"):
            raise ValueError(
                f"fault {fault.of} #{fault.nth}: only backend.stall says whether the write is "
                "applied, as True or False"
            )
        if rules.wrong_wait(fault.of, fault.seconds):
            if fault.seconds is not None:
                raise ValueError(
                    f"fault {fault.of} #{fault.nth}: {fault.of} takes no wait/delay in seconds "
                    "(an error does not)"
                )
            raise ValueError(
                f"fault {fault.of} #{fault.nth}: {fault.of} requires a wait/delay in seconds "
                "(how long the caller waits, or the fault's delay)"
            )
        scope = rules.fault_scope(fault.of)
        if rules.repeated((scope, fault.nth), faulted):
            if scope == "backend":
                raise ValueError(f"backend write #{fault.nth} has more than one fault")
            raise ValueError(f"{scope} #{fault.nth} has more than one fault")
    if sum(f.of == "user.mid_speech_hangup" for f in case.faults) > 1:
        raise ValueError("user.mid_speech_hangup may be declared at most once")
    http_intents = {route.intent for route in case.http if route.intent is not None}
    explicit_intents = {it.intent for it in case.intents}
    if http_intents and not case.effects and explicit_intents <= http_intents:
        for fault in case.faults:
            if (refused := rules.http_refusal(fault.of)) is not None:
                raise ValueError(f"{refused} (backend write {fault.nth})")
    if case.hangup is not None:
        seconds("hangup", case.hangup)
        if not case.speeches:
            raise ValueError(
                "the user hangs up after their last speech; a user who never speaks cannot"
            )
        late = [
            speech.start
            for speech in ordered
            if rules.after_hangup(speech.end_us, to_us(case.hangup))
        ]
        if late:
            raise ValueError(
                f"the user hangs up at {case.hangup} s, before the speech at {late[0]} s is over"
            )
    names = [it.intent for it in case.intents]
    if len(set(names)) != len(names):
        raise ValueError("an intent is declared more than once")


def check_intent_tools(case: Case, tools: set[str]) -> None:
    named = {name for intent in case.intents for name in intent.tools}
    named.update(name for route in case.http for name in route.tools)
    unknown = sorted(named - tools)
    if unknown:
        raise ValueError(f"intents name unknown tools {unknown}")


def declared_intents(
    explicit: list[Intent],
    effects: dict[str, Effect],
    speeches: Sequence[UserSpeech | Turn],
    contracts: dict[str, dict[str, Any]],
    http: Sequence[HttpRoute] = (),
) -> list[Intent]:
    """Include each effect's tool and check which intents the scripted user may retire."""
    intents = {it.intent: it for it in explicit}
    for tool, declared in sorted(effects.items()):
        known = intents.get(declared.intent, Intent(declared.intent))
        if tool not in known.tools:
            known = dataclasses.replace(known, tools=(*known.tools, tool))
        intents[declared.intent] = known
    for route in http:
        if route.intent is not None:
            known = intents.get(route.intent, Intent(route.intent))
            tools = tuple(dict.fromkeys((*known.tools, *route.tools)))
            intents[route.intent] = dataclasses.replace(known, tools=tools)
    unknown = sorted(set(contracts.get("A1", {}).get("reissue_allowed", ())) - intents.keys())
    if unknown:
        raise ValueError(f"reissue_allowed names undeclared intents {unknown}")
    for speech in speeches:
        undeclared = sorted(set(speech.retires) - intents.keys())
        if undeclared:
            if isinstance(speech, Turn):
                raise ValueError(f"turn retires undeclared intents {undeclared}")
            raise ValueError(f"speech at {speech.start} s retires undeclared intents {undeclared}")
    return list(intents.values())


def declared_delays(case: Case, of: str) -> dict[int, int]:
    return {d.nth: to_us(d.seconds) for d in case.delays if d.of == of}


def declared_faults(case: Case, of: str) -> dict[int, int | None]:
    return {
        f.nth: None if f.seconds is None else to_us(f.seconds) for f in case.faults if f.of == of
    }


def backend_faults(case: Case) -> dict[int, tuple[str, int | None]]:
    return {
        f.nth: (f.of, None if f.seconds is None else to_us(f.seconds))
        for f in case.faults
        if f.of.startswith("backend.")
    }


def stalls_applied(case: Case) -> frozenset[int]:
    """The backend writes whose declared ``backend.stall`` applies the write at read."""
    return frozenset(f.nth for f in case.faults if f.of == "backend.stall" and f.applied)


def encode_fault(fault: Fault) -> dict[str, Any]:
    """``fault`` as a case or a ledger header holds it; ``applied`` only when it is true."""
    encoded: dict[str, Any] = {
        "of": fault.of,
        "nth": fault.nth,
        "us": None if fault.seconds is None else to_us(fault.seconds),
    }
    return {**encoded, "applied": True} if fault.applied else encoded
