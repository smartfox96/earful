"""A case as data (earful.case/1): everything about a scenario except its code, and the
variables through which its times are moved."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator

from . import case_rules as rules
from .unicode import has_transcript
from .validator import IntegerValidator

SCHEMA = "earful.case/1"
SCHEMA_MINOR = 0
SCHEMA_FILE = "earful.case-1.schema.json"

Case = dict[str, Any]


@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    text = resources.files(__package__).joinpath("schemas").joinpath(SCHEMA_FILE).read_text("utf-8")
    return json.loads(text)


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = load_schema()
    Draft202012Validator.check_schema(schema)
    return IntegerValidator(schema)


def schema_errors(case: Any) -> list[str]:
    """Structural errors in an encoded case."""
    return [
        f"{'/'.join(str(p) for p in error.absolute_path) or 'case'}: {error.message}"
        for error in sorted(
            _validator().iter_errors(case), key=lambda e: list(map(str, e.absolute_path))
        )
    ]


def validate(case: Any) -> list[str]:
    """Every reason a saved case is invalid, in document order."""
    if errors := schema_errors(case):
        return errors
    last_end = None
    for n, speech in enumerate(case["speeches"]):
        if rules.empty_speech(speech["start_us"], speech["end_us"]):
            errors.append(f"speeches/{n}: must end after it starts")
        if speech["expects_reply"] and not has_transcript(speech["transcript"]):
            errors.append(f"speeches/{n}: expects_reply requires a speech with a transcript")
        if last_end is not None and rules.overlaps(last_end, speech["start_us"]):
            errors.append(f"speeches/{n}: starts before the speech before it has ended")
        last_end = speech["end_us"]
    if case["hangup_us"] is not None and last_end is None:
        # The hangup is timed from the origin, which the user's first audio sets.
        errors.append("hangup_us: a user who never speaks cannot hang up")
    elif (
        case["hangup_us"] is not None
        and last_end is not None
        and rules.after_hangup(last_end, case["hangup_us"])
    ):
        errors.append("hangup_us: the user hangs up before their last speech is over")
    declared: set[tuple[str, int]] = set()
    if any(rules.repeated((d["of"], d["nth"]), declared) for d in case["delays"]):
        errors.append("delays: a delay is declared more than once")
    faulted: set[tuple[str, int]] = set()
    for fault in case["faults"]:
        scope = rules.fault_scope(fault["of"])
        if rules.repeated((scope, fault["nth"]), faulted):
            if scope == "backend":
                errors.append("faults: a backend write has more than one fault")
            else:
                errors.append(f"faults: {scope} occurrence {fault['nth']} has more than one fault")
            break
    if sum(f["of"] == "user.mid_speech_hangup" for f in case["faults"]) > 1:
        errors.append("faults: user.mid_speech_hangup may be declared at most once")
    for n, fault in enumerate(case["faults"]):
        if fault.get("applied") is not None and fault["of"] != "backend.stall":
            errors.append(f"faults/{n}: only backend.stall says whether the write is applied")
        if rules.wrong_wait(fault["of"], fault["us"]):
            if fault["us"] is not None:
                errors.append(f"faults/{n}: {fault['of']} takes no wait/delay in microseconds")
            else:
                errors.append(f"faults/{n}: {fault['of']} requires a wait/delay in microseconds")
    return errors


def canonical(case: Case) -> str:
    """One line of JSON that is the same for the same case: what a run is keyed by."""
    return json.dumps(case, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def keeping_speeches(case: Case, keep: Sequence[int]) -> Case:
    """``case`` keeping only the speeches at indices ``keep``, dropping speech-indexed faults
    for removed speeches and renumbering surviving speech-indexed faults."""
    out = copy.deepcopy(case)
    kept = list(keep)
    remap = {old_idx + 1: new_idx + 1 for new_idx, old_idx in enumerate(kept)}
    out["speeches"] = [out["speeches"][i] for i in kept]
    new_faults: list[dict[str, Any]] = []
    for fault in out["faults"]:
        if fault["of"] in SPEECH_FAULT_KINDS:
            mapped = remap.get(fault["nth"])
            if mapped is None:
                continue
            fault["nth"] = mapped
        new_faults.append(fault)
    out["faults"] = new_faults
    return out


def without_speech(case: Case, index: int) -> Case:
    return keeping_speeches(case, [i for i in range(len(case["speeches"])) if i != index])


def with_speech_inserted(case: Case, speech: dict[str, Any]) -> Case:
    """Insert ``speech`` in ``start_us`` order and shift speech-indexed faults after it."""
    out = copy.deepcopy(case)
    speeches = out["speeches"]
    at = 0
    while at < len(speeches) and speeches[at]["start_us"] <= speech["start_us"]:
        at += 1
    speeches.insert(at, copy.deepcopy(speech))
    for fault in out["faults"]:
        if fault["of"] in SPEECH_FAULT_KINDS and fault["nth"] > at:
            fault["nth"] += 1
    return out


def without_faults(case: Case) -> Case:
    out = copy.deepcopy(case)
    out["faults"] = []
    return out


@dataclass(frozen=True, order=True)
class Variable:
    """One time in a case that can be moved on its own.

    ``kind`` is one of ``SPEECH_KINDS``, ``DELAY_KINDS``, ``WAIT`` or ``HANGUP``. ``index`` is
    the speech's position, the occurrence from 1 of a delay or a write, or 0 for the hangup.
    """

    kind: str
    index: int

    def __str__(self) -> str:
        return f"{self.kind} {self.index}"


SPEECH_KINDS = ("speech.position", "speech.end", "speech.stt_delay")
DELAY_KINDS = ("llm.ttft", "llm.duration", "tts.ttfb", "backend.latency")
WAIT = "backend.wait"  # how long the caller of a write with a timeout or a drop waits
HANGUP = "user.hangup"
FAULT_KINDS = (
    "backend.error",
    "backend.timeout",
    "backend.drop",
    "backend.stall",
    "backend.applied_then_error",
)
PROVIDER_FAULT_KINDS = (
    "stt.trailing_interim",
    "stt.revise",
    "llm.stall",
    "llm.cancelled_stream",
    "llm.tool_only",
    "tts.drop_word_events",
    "tts.burst",
    "tts.stall",
    "tts.reconnect_delay",
    "http.connection_reset",
    "http.connection_aborted",
    "http.connection_refused",
    "turn.early_eou",
    "turn.late_eou",
)
LIFECYCLE_FAULT_KINDS = (
    "user.mid_speech_hangup",
    "client.duplicate_write",
    "session.close_with_write_pending",
)
SPEECH_FAULT_KINDS = (
    "stt.trailing_interim",
    "stt.revise",
    "turn.early_eou",
    "turn.late_eou",
    "user.mid_speech_hangup",
)
ALL_FAULT_KINDS = (*FAULT_KINDS, *PROVIDER_FAULT_KINDS, *LIFECYCLE_FAULT_KINDS)
FAULT_PROFILES: dict[str, tuple[str, ...]] = {
    "backend": FAULT_KINDS,
    "providers": PROVIDER_FAULT_KINDS,
    "lifecycle": LIFECYCLE_FAULT_KINDS,
    "all": ALL_FAULT_KINDS,
}


def value(case: Case, variable: Variable) -> int | None:
    """What ``variable`` is in ``case``, in microseconds. None for a delay the case does
    not declare, or for the hangup of a user who stays."""
    if variable.kind == HANGUP:
        return case["hangup_us"]
    if variable.kind in SPEECH_KINDS:
        speech = case["speeches"][variable.index]
        return {
            "speech.position": speech["start_us"],
            "speech.end": speech["end_us"],
            "speech.stt_delay": speech["stt_delay_us"],
        }[variable.kind]
    if variable.kind == WAIT:
        return next(
            (
                f["us"]
                for f in case["faults"]
                if f["of"].startswith("backend.") and f["nth"] == variable.index
            ),
            None,
        )
    return next(
        (d["us"] for d in case["delays"] if (d["of"], d["nth"]) == (variable.kind, variable.index)),
        None,
    )


def with_value(case: Case, variable: Variable, us: int) -> Case | None:
    """``case`` with ``variable`` set to ``us``, or None if that is not a valid case:
    speeches keep their order and may not overlap, and a hangup follows the last speech."""
    if us < 0:
        return None
    out = copy.deepcopy(case)
    if variable.kind == HANGUP:
        out["hangup_us"] = us
        return None if validate(out) else out
    if variable.kind == WAIT:
        fault = next(
            (
                f
                for f in out["faults"]
                if f["of"].startswith("backend.")
                and f["nth"] == variable.index
                and f["us"] is not None
            ),
            None,
        )
        if fault is None:
            return None  # the write has no fault with a wait to move
        fault["us"] = us
        return out
    if variable.kind in DELAY_KINDS:
        out["delays"] = [
            d for d in out["delays"] if (d["of"], d["nth"]) != (variable.kind, variable.index)
        ]
        out["delays"].append({"of": variable.kind, "nth": variable.index, "us": us})
        out["delays"].sort(key=lambda d: (d["of"], d["nth"]))
        return out
    speech = out["speeches"][variable.index]
    if variable.kind == "speech.position":
        speech["start_us"], speech["end_us"] = us, us + speech["end_us"] - speech["start_us"]
    elif variable.kind == "speech.end":
        speech["end_us"] = us
    else:
        speech["stt_delay_us"] = us
    return None if validate(out) else out


def without_delay(case: Case, variable: Variable) -> Case:
    """``case`` with a declared delay dropped: the scenario's code chooses it again."""
    out = copy.deepcopy(case)
    out["delays"] = [
        d for d in out["delays"] if (d["of"], d["nth"]) != (variable.kind, variable.index)
    ]
    return out


def without_hangup(case: Case) -> Case:
    out = copy.deepcopy(case)
    out["hangup_us"] = None
    return out


def with_fault(case: Case, of: str, nth: int, us: int | None = None) -> Case | None:
    """``case`` with a fault declared for ``nth``, or None if that scope already has one."""
    scope = rules.fault_scope(of)
    if any(rules.fault_scope(f["of"]) == scope and f["nth"] == nth for f in case["faults"]):
        return None
    out = copy.deepcopy(case)
    out["faults"].append({"of": of, "nth": nth, "us": us})
    out["faults"].sort(key=lambda f: (f["of"], f["nth"]))
    return None if validate(out) else out


# A declared delay or fault -> the event that counts its occurrences, and what they are.
_COUNTED_BY = {
    "llm.ttft": ("llm.request", "model call"),
    "llm.duration": ("llm.request", "model call"),
    "tts.ttfb": ("tts.synthesized", "utterance"),
}


def unused_effects(events: list[dict[str, Any]]) -> dict[str, str]:
    """Each declared effect whose tool was neither on the starting agent nor called."""
    scenario = events[0]["data"]["scenario"]
    tools = set(scenario["witnessed_tools"])
    for event in events:
        if event["kind"] == "tool.called":
            tools.add(event["data"]["name"])
    return {
        effect["tool"]: (
            f"effect for {effect['tool']!r} was declared and unused. "
            f"The starting tools were {scenario['witnessed_tools']}."
        )
        for effect in scenario.get("effects", ())
        if effect["tool"] not in tools
    }


def unapplied(events: list[dict[str, Any]]) -> list[str]:
    """Each effect, delay or fault a run's header declares that the run never reached."""
    if not events or events[0].get("kind") != "run.start":
        return []
    scenario = events[0]["data"]["scenario"]
    out = list(unused_effects(events).values())
    injected = {
        (e["data"]["of"], e["data"]["nth"])
        for e in events
        if e["kind"] == "provider.fault_injected"
    }
    for declared in [*scenario.get("delays", []), *scenario.get("faults", [])]:
        if declared["of"] in (*PROVIDER_FAULT_KINDS, *LIFECYCLE_FAULT_KINDS):
            if (declared["of"], declared["nth"]) not in injected:
                out.append(f"{declared['of']} {declared['nth']}: the fault was never injected")
            continue
        counted, noun = _COUNTED_BY.get(declared["of"], ("effect.requested", "write"))
        if declared["of"] == "tts.ttfb":
            made = sum(e["kind"] == counted and not e["data"].get("supplied_audio") for e in events)
        else:
            made = sum(e["kind"] == counted for e in events)
        if declared["nth"] > made:
            out.append(f"{declared['of']} {declared['nth']}: the run made {made} {noun}(s)")
    return out


def http_writes(events: list[dict[str, Any]]) -> dict[int, int]:
    """Each backend write an HTTP request made, by write number: the request's number. A
    ledger from before the link (no ``client`` on its requests) has each such request
    recorded just before its write."""
    linked = any("client" in e["data"] for e in events if e["kind"] == "http.requested")
    out: dict[int, int] = {}
    for before, event in zip([None, *events], events):
        if event["kind"] != "effect.requested":
            continue
        data = event["data"]
        if linked:
            if data.get("http") is not None:
                out[data["request"]] = data["http"]
        elif (
            before is not None
            and before["kind"] == "http.requested"
            and (before["data"]["intent"], before["data"]["tool"]) == (data["intent"], data["tool"])
        ):
            out[data["request"]] = before["data"]["request"]
    return out


def refused_on_http(case: Case, events: list[dict[str, Any]]) -> str | None:
    """Why a stored case and the ledger it gave are refused: a fault an HTTP write cannot
    take (``case_rules.HTTP_FAULTS``), named with the write. None if nothing is refused."""
    writes = http_writes(events)
    for fault in case["faults"]:
        text = rules.http_refusal(fault["of"])
        if text is not None and fault["nth"] in writes:
            return f"{text} (backend write {fault['nth']})"
    return None


def backend_kinds(events: list[dict[str, Any]], kinds: tuple[str, ...]) -> dict[int, list[str]]:
    """For each backend write of a run, the kinds of ``kinds`` a search may add to it: an HTTP
    write takes the rows of the HTTP table, an ``effect()`` write the kinds it always took."""
    on_http = set(rules.http_write_faults())
    writes = http_writes(events)
    return {
        e["data"]["request"]: [
            of
            for of in kinds
            if of in FAULT_KINDS
            and (of in on_http if e["data"]["request"] in writes else of not in rules.HTTP_ONLY)
        ]
        for e in events
        if e["kind"] == "effect.requested"
    }


__all__ = [
    "ALL_FAULT_KINDS",
    "DELAY_KINDS",
    "FAULT_KINDS",
    "FAULT_PROFILES",
    "HANGUP",
    "LIFECYCLE_FAULT_KINDS",
    "PROVIDER_FAULT_KINDS",
    "SCHEMA",
    "SPEECH_FAULT_KINDS",
    "SPEECH_KINDS",
    "WAIT",
    "Case",
    "Variable",
    "backend_kinds",
    "canonical",
    "http_writes",
    "keeping_speeches",
    "load_schema",
    "refused_on_http",
    "unapplied",
    "unused_effects",
    "validate",
    "value",
    "with_fault",
    "with_speech_inserted",
    "with_value",
    "without_delay",
    "without_faults",
    "without_hangup",
    "without_speech",
]
