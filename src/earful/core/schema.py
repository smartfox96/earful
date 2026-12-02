"""Validation of earful.ledger/2, and the one definition of a valid run."""

from __future__ import annotations

import json
from functools import cache, lru_cache
from importlib import resources
from typing import Any

from jsonschema import Draft202012Validator

from .case import unused_effects
from .ledger import HARNESS_KINDS, LAST_READER, SCHEMA, WITNESSES, run_id
from .ledger_rules import BY_KIND, Walk, check_references, locate
from .validator import IntegerValidator, checked_once

Event = dict[str, Any]

SCHEMA_FILE = "earful.ledger-2.schema.json"


@lru_cache(maxsize=1)
def load_schema() -> dict[str, Any]:
    """The JSON Schema for one ledger event."""
    text = resources.files(__package__).joinpath("schemas").joinpath(SCHEMA_FILE).read_text("utf-8")
    return json.loads(text)


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = load_schema()
    Draft202012Validator.check_schema(schema)
    return IntegerValidator(schema)


@cache
def _validator_for(kind: str) -> Draft202012Validator:
    # Rules for other kinds cannot apply, and testing them all was most of the cost.
    schema = load_schema()
    rules = [
        rule
        for rule in schema["allOf"]
        if rule["if"]["properties"]["kind"].get("const", kind)
        == kind  # its own rule, and any not tied to one kind
    ]
    return IntegerValidator({**schema, "allOf": rules})


def event_errors(event: Any) -> list[Any]:
    """The schema's errors for one event, ordered by where in the event they are."""
    kind = event.get("kind") if isinstance(event, dict) else None
    if isinstance(kind, str) and kind in kinds():
        validator = _validator_for(kind)
    elif isinstance(kind, str) and kind.startswith("fw."):
        validator = _validator_for("fw.")
    else:
        validator = _validator()
    return sorted(validator.iter_errors(event), key=lambda e: list(map(str, e.absolute_path)))


@lru_cache(maxsize=1)
def kinds() -> dict[str, str]:
    """Every Earful-owned event kind and the source that records it."""
    out = {}
    for rule in load_schema()["allOf"]:
        kind = rule["if"]["properties"]["kind"].get("const")
        if kind is not None:
            out[kind] = rule["then"]["properties"]["source"]["const"]
    return out


def refused(events: list[Event]) -> str | None:
    """Why this version of Earful does not read the ledger at all, in one line, or None."""
    named = {
        event["schema"]
        for event in events
        if isinstance(event, dict) and isinstance(event.get("schema"), str)
    }
    if len(named) == 1 and (other := named.pop()) != SCHEMA:
        if other in LAST_READER:
            last = LAST_READER[other]
            return f"the ledger is {other}, which Earful {last} is the last release to read"
        return f"the ledger is {other}, and this version of Earful reads {SCHEMA}"
    first = events[0] if isinstance(events[0], dict) else {}
    data = first.get("data") if first.get("kind") == "run.start" else None
    named_witnesses = data.get("witnesses") if isinstance(data, dict) else None
    if isinstance(named_witnesses, list):
        unknown = [w for w in named_witnesses if isinstance(w, str) and w not in WITNESSES]
        if unknown:
            return (
                f"the ledger names the witness {unknown[0]!r}, which this version of Earful "
                "does not know"
            )
    return None


def validate(events: list[Event]) -> list[str]:
    """Every way ``events`` departs from earful.ledger/2. An empty list means valid."""
    if not events:
        return ["ledger is empty"]
    reason = refused(events)
    if reason is not None:
        return [reason]

    errors: list[str] = []
    with checked_once():
        for i, event in enumerate(events):
            for error in event_errors(event):
                path = "/".join(str(p) for p in error.absolute_path) or "event"
                errors.append(f"{locate(i, event)}: {path}: {error.message}")
    if errors:
        return errors  # order and references are only meaningful on well-formed events
    _check_ledger(events, errors)
    return errors


def _check_ledger(events: list[Event], errors: list[str]) -> None:
    if not _framed(events, errors):
        return
    header = events[0]["data"]
    _check_sequence(events, run_id(header), errors)
    _check_witnessed(events, header["witnesses"], errors)
    scenario = header["scenario"]
    _check_speeches(scenario["speeches"], errors)
    declared = _check_intents(scenario, errors)
    _check_effects(scenario, events, errors)
    origins = [e for e in events if e["kind"] == "user.origin"]
    if len(origins) > 1:
        errors.append("user.origin recorded more than once")
    _check_hangup(events, header, origins, errors)
    walk = Walk(scenario["speeches"], declared, origins[0]["seq"] if origins else None, errors)
    vad_cfg = scenario["providers"]["vad"]
    walk.segments(vad_cfg["min_silence_us"], vad_cfg["min_speech_us"])
    for i, e in enumerate(events):
        check = BY_KIND.get(e["kind"])
        if check is not None:
            check(walk, e, locate(i, e))
    check_references(walk)


def _framed(events: list[Event], errors: list[str]) -> bool:
    kinds_seen = [e["kind"] for e in events]
    if kinds_seen[0] != "run.start" or kinds_seen.count("run.start") != 1:
        errors.append("the ledger must begin with its only run.start")
    if kinds_seen.count("history.final") != 1:
        errors.append("the ledger must contain exactly one history.final")
    if kinds_seen[-1] != "run.end" or kinds_seen.count("run.end") != 1:
        errors.append("the ledger must end with its only run.end")
    return not errors


def _check_sequence(events: list[Event], run: str, errors: list[str]) -> None:
    last_t = 0
    for i, e in enumerate(events):
        where = locate(i, e)
        if e["seq"] != i:
            errors.append(f"{where}: seq {e['seq']}, expected {i}")
        if e["t_us"] < last_t:
            errors.append(f"{where}: t_us {e['t_us']} is earlier than the previous event")
        last_t = max(last_t, e["t_us"])
        if e["run"] != run:
            errors.append(f"{where}: run {e['run']!r} is not the digest of run.start ({run!r})")
        if e.get("schema_minor", 0) != events[0].get("schema_minor", 0):
            errors.append(f"{where}: schema_minor differs from run.start")


def _check_witnessed(events: list[Event], witnesses: list[str], errors: list[str]) -> None:
    named = set(witnesses)
    recorded_by = {kind: witness for witness, kinds in WITNESSES.items() for kind in kinds}
    for i, e in enumerate(events):
        kind = e["kind"]
        witness = "framework" if kind.startswith("fw.") else recorded_by.get(kind)
        if kind not in HARNESS_KINDS and witness not in named:
            errors.append(
                f"{locate(i, e)}: the {witness} witness records it, and run.start does not name it"
            )


def _check_speeches(speeches: list[dict[str, Any]], errors: list[str]) -> None:
    for n, speech in enumerate(speeches):
        if speech["speech"] != n:
            errors.append(f"run.start speech {n}: speech index must be {n}")
        if speech["end_us"] < speech["start_us"]:
            errors.append(f"run.start speech {n}: ends before it starts")
        if n and speech["start_us"] < speeches[n - 1]["end_us"]:
            errors.append(f"run.start speech {n}: starts before speech {n - 1} has ended")


def _check_intents(scenario: dict[str, Any], errors: list[str]) -> set[str]:
    """The intents the scenario declares."""
    intents = [it["intent"] for it in scenario["intents"]]
    if len(set(intents)) != len(intents):
        errors.append("run.start: an intent is declared more than once")
    declared = set(intents)
    for n, speech in enumerate(scenario["speeches"]):
        for intent in speech["retires"]:
            if intent not in declared:
                errors.append(f"run.start speech {n}: retires undeclared intent {intent!r}")
    return declared


def _check_effects(scenario: dict[str, Any], events: list[Event], errors: list[str]) -> None:
    replaced = [effect["tool"] for effect in scenario.get("effects", [])]
    if len(set(replaced)) != len(replaced):
        errors.append("run.start: a tool has more than one effect")
    unused = unused_effects(events)
    disclosed = events[-1]["data"].get("unapplied", [])
    for effect in scenario.get("effects", []):
        tool, intent = effect["tool"], effect["intent"]
        if tool in unused and unused[tool] not in disclosed:
            errors.append(f"run.start: an effect is declared for {tool!r}, which is not witnessed")
        carried_out_by = next(
            (it["tools"] for it in scenario["intents"] if it["intent"] == intent), None
        )
        if carried_out_by is None:
            errors.append(f"run.start: the effect of {tool!r} is for undeclared intent {intent!r}")
        elif tool not in carried_out_by:
            errors.append(f"run.start: {tool!r} is not among the tools of its intent {intent!r}")


def _check_hangup(
    events: list[Event], header: dict[str, Any], origins: list[Event], errors: list[str]
) -> None:
    scenario = header["scenario"]
    speeches = scenario["speeches"]
    mid_hangup = next(
        (f for f in scenario.get("faults", ()) if f["of"] == "user.mid_speech_hangup"),
        None,
    )
    if mid_hangup is not None and 1 <= mid_hangup["nth"] <= len(speeches):
        speech = speeches[mid_hangup["nth"] - 1]
        span = speech["end_us"] - speech["start_us"]
        delta = span // 2 if mid_hangup["us"] is None else max(0, min(mid_hangup["us"], span))
        expected_hangup_us: int | None = speech["start_us"] + delta
    else:
        expected_hangup_us = scenario["hangup_us"]
    hangups = [e for e in events if e["kind"] == "user.hangup"]
    if len(hangups) > 1:
        errors.append("user.hangup recorded more than once")
    for e in hangups[:1]:
        where = locate(e["seq"], e)
        if expected_hangup_us is None:
            errors.append(f"{where}: the scenario declares no hangup")
        elif not origins or origins[0]["seq"] > e["seq"]:
            errors.append(f"{where}: comes before user.origin")
        elif header["clock"] == "virtual" and (
            e["t_us"] != origins[0]["t_us"] + expected_hangup_us
        ):
            # To the microsecond, which only a virtual clock can keep.
            errors.append(
                f"{where}: not at the declared time, {expected_hangup_us} us after the origin"
            )
    if scenario["hangup_us"] is not None and any(
        s["end_us"] > scenario["hangup_us"] for s in speeches
    ):
        errors.append("run.start: the user hangs up before a speech is over")


def validity(events: list[Event]) -> list[str]:
    """Every reason this run may not produce verdicts. An empty list means the run is valid."""
    errors = validate(events)
    reasons = [f"schema: {e}" for e in errors]
    header = events[0].get("data") if events and isinstance(events[0], dict) else None
    clock = header.get("clock") if isinstance(header, dict) else None
    if isinstance(clock, str) and clock != "virtual":
        reasons.append(f"the run was on the {clock} clock")
    if errors:
        return reasons  # the counters are only meaningful in a well-formed ledger
    end = events[-1]["data"]
    if end["stamp_errors"]:
        reasons.append(f"{end['stamp_errors']} audio samples reached the sink altered")
    if end["executor_calls"]:
        reasons.append(
            f"{end['executor_calls']} pieces of work left the virtual clock for a thread"
        )
    if end["underruns"]:
        reasons.append(f"playout ran ahead of its audio {end['underruns']} times")
    reasons += [f"harness error: {e}" for e in end["harness_errors"]]
    return reasons


__all__ = ["kinds", "load_schema", "refused", "validate", "validity"]
