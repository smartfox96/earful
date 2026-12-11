"""The rules of earful.ledger/2 that span events, which a per-line schema cannot state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

Event = dict[str, Any]


def locate(index: int, event: Any) -> str:
    kind = event.get("kind") if isinstance(event, dict) else None
    return f"event {index} ({kind})" if isinstance(kind, str) else f"event {index}"


@dataclass
class Walk:
    """What the checks of single events have seen of the run so far."""

    speeches: list[dict[str, Any]]
    declared: set[str]
    origin_seq: int | None
    errors: list[str]
    opens: set[int] = field(default_factory=set)  # speeches that open a segment the VAD hears
    closes: set[int] = field(default_factory=set)
    speech_events: set[tuple[str, int]] = field(default_factory=set)
    requests: set[int] = field(default_factory=set)
    responses: set[int] = field(default_factory=set)
    parts: set[tuple[int, int]] = field(default_factory=set)  # (call, part) of each utterance
    call_ids: set[str] = field(default_factory=set)
    utterances: set[int] = field(default_factory=set)
    synthesis: dict[int, Event] = field(default_factory=dict)
    stamp_owner: dict[int, int] = field(default_factory=dict)  # stamp -> its utterance
    tools: set[int] = field(default_factory=set)
    tool_outcomes: set[int] = field(default_factory=set)
    http_requests: set[int] = field(default_factory=set)
    effect_requests: dict[int, str] = field(default_factory=dict)
    effect_outcomes: set[int] = field(default_factory=set)
    gave_up: set[int] = field(default_factory=set)  # writes whose caller stopped waiting
    receipts: set[str] = field(default_factory=set)
    started: set[int] = field(default_factory=set)
    paused: set[int] = field(default_factory=set)
    finished: set[int] = field(default_factory=set)
    playouts: list[Event] = field(default_factory=list)
    truncations: list[Event] = field(default_factory=list)
    delivered: set[int] = field(default_factory=set)  # speeches whose final transcript came
    contexts: list[tuple[Event, list[dict[str, Any]]]] = field(default_factory=list)

    def segments(self, min_silence: int, min_speech: int = 0) -> None:
        # What a VAD hears as one segment: a segment opens only on a speech at least
        # min_speech long, and speech that resumes within its silence window continues it.
        speeches = self.speeches
        groups: list[list[int]] = []
        for n, speech in enumerate(speeches):
            if groups and speech["start_us"] - speeches[groups[-1][-1]]["end_us"] < min_silence:
                groups[-1].append(n)
            elif speech["end_us"] - speech["start_us"] >= min_speech:
                groups.append([n])
        for group in groups:
            self.opens.add(group[0])
            self.closes.add(group[-1])


def _user_event(walk: Walk, e: Event, where: str) -> None:
    k, d, errors = e["kind"], e["data"], walk.errors
    if d["speech"] >= len(walk.speeches):
        errors.append(f"{where}: speech {d['speech']} is not declared")
    elif (k == "user.vad_start" and d["speech"] not in walk.opens) or (
        k == "user.vad_end" and d["speech"] not in walk.closes
    ):
        does = "open" if k == "user.vad_start" else "close"
        errors.append(f"{where}: speech {d['speech']} does not {does} a segment the VAD would hear")
    if walk.origin_seq is None or walk.origin_seq > e["seq"]:
        errors.append(f"{where}: comes before user.origin")
    if (k, d["speech"]) in walk.speech_events:
        errors.append(f"{where}: recorded twice for speech {d['speech']}")
    walk.speech_events.add((k, d["speech"]))
    if k == "user.transcript_final":
        walk.delivered.add(d["speech"])


def _user_interim(walk: Walk, e: Event, where: str) -> None:
    d, errors = e["data"], walk.errors
    if d["speech"] >= len(walk.speeches):
        errors.append(f"{where}: speech {d['speech']} is not declared")
    if walk.origin_seq is None or walk.origin_seq > e["seq"]:
        errors.append(f"{where}: comes before user.origin")


def _llm_request(walk: Walk, e: Event, where: str) -> None:
    d = e["data"]
    if d["call"] in walk.requests:
        walk.errors.append(f"{where}: call {d['call']} requested twice")
    if (d["handle"] is None) != (d["step"] is None):
        walk.errors.append(f"{where}: a handle and its step are set together")
    requested_seq = d.get("requested_seq")
    if requested_seq is not None and requested_seq > e["seq"]:
        walk.errors.append(f"{where}: requested_seq {requested_seq} comes after the request")
    walk.requests.add(d["call"])
    walk.contexts.append((e, d["items"]))


def _items(walk: Walk, e: Event, where: str) -> None:
    walk.contexts.append((e, e["data"].get("items", [])))


def _committed(walk: Walk, e: Event, where: str) -> None:
    walk.contexts.append((e, [e["data"]["item"]]))


def _llm_response(walk: Walk, e: Event, where: str) -> None:
    d, errors = e["data"], walk.errors
    if d["call"] not in walk.requests or d["call"] in walk.responses:
        errors.append(f"{where}: call {d['call']} has no open request")
    walk.responses.add(d["call"])
    for tool_call in d["tool_calls"]:
        if tool_call["call_id"] in walk.call_ids:
            errors.append(f"{where}: tool call id {tool_call['call_id']!r} is used twice")
        walk.call_ids.add(tool_call["call_id"])
    words = len(d["text"].split())
    for claim in d["claims"]:
        if not claim["first_word"] <= claim["last_word"] < words:
            errors.append(f"{where}: claim {claim} does not fit the reply")
        if claim["intent"] not in walk.declared:
            errors.append(
                f"{where}: claim names undeclared intent {claim['intent']!r}; "
                "the scenario has to list it among its intents"
            )


def _tts_synthesized(walk: Walk, e: Event, where: str) -> None:
    d, errors = e["data"], walk.errors
    if d["started_us"] > e["t_us"]:
        errors.append(f"{where}: synthesis starts after it was recorded")
    if d["call"] is not None:
        if d["call"] not in walk.responses:
            errors.append(f"{where}: call {d['call']} has no response")
        key = (d["call"], d["part"])
        if key in walk.parts:
            errors.append(f"{where}: call {d['call']} part {d['part']} is synthesized twice")
        walk.parts.add(key)
    elif d["part"] != 0:
        errors.append(f"{where}: an utterance with no call must be part 0")
    if not len(d["stamps"]) == len(d["word_samples"]) == len(d["text"].split()):
        errors.append(f"{where}: one stamp and one sample count per word expected")
    if d["utterance"] in walk.utterances:
        errors.append(f"{where}: utterance {d['utterance']} synthesized twice")
    walk.utterances.add(d["utterance"])
    walk.synthesis[d["utterance"]] = e
    for stamp in d["stamps"]:
        if stamp in walk.stamp_owner:
            errors.append(f"{where}: stamp {stamp} is used twice")
        walk.stamp_owner[stamp] = d["utterance"]


def _tool_called(walk: Walk, e: Event, where: str) -> None:
    d = e["data"]
    if d.get("call_id") is not None and d["call_id"] not in walk.call_ids:
        walk.errors.append(f"{where}: no model response requested call {d['call_id']!r}")
    if d["tool"] in walk.tools:
        walk.errors.append(f"{where}: tool {d['tool']} called twice")
    walk.tools.add(d["tool"])


def _tool_outcome(walk: Walk, e: Event, where: str) -> None:
    d = e["data"]
    if d["tool"] not in walk.tools or d["tool"] in walk.tool_outcomes:
        walk.errors.append(f"{where}: tool {d['tool']} has no open call")
    walk.tool_outcomes.add(d["tool"])


def _http_requested(walk: Walk, e: Event, where: str) -> None:
    d, errors = e["data"], walk.errors
    if d["request"] != len(walk.http_requests) + 1 or d["request"] in walk.http_requests:
        errors.append(f"{where}: HTTP request ordinals must count from 1")
    if d["tool"] is not None and d["tool"] not in walk.tools:
        errors.append(f"{where}: tool {d['tool']} was never called")
    if d["intent"] is not None and d["intent"] not in walk.declared:
        errors.append(f"{where}: HTTP request for undeclared intent {d['intent']!r}")
    retry_of = d.get("retry_of")
    if retry_of is not None and (retry_of not in walk.http_requests or retry_of >= d["request"]):
        errors.append(f"{where}: retry_of {retry_of} does not name an earlier HTTP request")
    walk.http_requests.add(d["request"])


def _http_client_closed(walk: Walk, e: Event, where: str) -> None:
    req = e["data"]["request"]
    if req not in walk.http_requests:
        walk.errors.append(f"{where}: HTTP request {req} was never requested")


def _effect_requested(walk: Walk, e: Event, where: str) -> None:
    d, errors = e["data"], walk.errors
    if d["request"] in walk.effect_requests:
        errors.append(f"{where}: request {d['request']} made twice")
    if d["tool"] is not None and d["tool"] not in walk.tools:
        errors.append(f"{where}: tool {d['tool']} was never called")
    if d["intent"] not in walk.declared:
        errors.append(
            f"{where}: write for undeclared intent {d['intent']!r}; "
            "the scenario has to list it among its intents"
        )
    walk.effect_requests[d["request"]] = d["intent"]


def _effect_outcome(walk: Walk, e: Event, where: str) -> None:
    k, d, errors = e["kind"], e["data"], walk.errors
    effect_requests, effect_outcomes = walk.effect_requests, walk.effect_outcomes
    if d["request"] not in effect_requests or d["request"] in effect_outcomes:
        errors.append(f"{where}: request {d['request']} has no open request")
    elif effect_requests[d["request"]] != d["intent"]:
        errors.append(f"{where}: intent differs from the request's")
    effect_outcomes.add(d["request"])
    if k == "effect.committed":
        if d["receipt"] in walk.receipts:
            errors.append(f"{where}: receipt {d['receipt']!r} was already committed")
        walk.receipts.add(d["receipt"])
    elif k == "effect.deduplicated" and d["receipt"] not in walk.receipts:
        errors.append(f"{where}: receipt {d['receipt']!r} was never committed")


def _effect_timed_out(walk: Walk, e: Event, where: str) -> None:
    # The caller gave up. The write may commit before or after, or never.
    d, errors = e["data"], walk.errors
    effect_requests, gave_up = walk.effect_requests, walk.gave_up
    if d["request"] not in effect_requests or d["request"] in gave_up:
        errors.append(f"{where}: request {d['request']} was not made, or its caller gave up twice")
    elif effect_requests[d["request"]] != d["intent"]:
        errors.append(f"{where}: intent differs from the request's")
    gave_up.add(d["request"])


def _playout_started(walk: Walk, e: Event, where: str) -> None:
    d = e["data"]
    if d["segment"] in walk.started or d["segment"] in walk.finished:
        walk.errors.append(f"{where}: segment {d['segment']} cannot start here")
    walk.started.add(d["segment"])
    walk.playouts.append(e)


def _playout_paused_or_resumed(walk: Walk, e: Event, where: str) -> None:
    k, d = e["kind"], e["data"]
    if d["segment"] not in walk.started or d["segment"] in walk.finished:
        walk.errors.append(f"{where}: segment {d['segment']} is not playing")
    elif (k == "playout.paused") == (d["segment"] in walk.paused):
        walk.errors.append(f"{where}: a segment pauses while playing and resumes while paused")
    walk.paused ^= {d["segment"]}


def _playout_finished(walk: Walk, e: Event, where: str) -> None:
    d, errors = e["data"], walk.errors
    if d["segment"] in walk.finished:
        errors.append(f"{where}: segment {d['segment']} finished twice")
    if d["audible"] != (d["segment"] in walk.started):
        errors.append(f"{where}: audible must match whether the segment started")
    walk.finished.add(d["segment"])
    walk.playouts.append(e)
    done = d["words_completed_us"]
    if len(done) != len(d["words_played"]):
        errors.append(f"{where}: one completion time per played word expected")
    if any(t > e["t_us"] for t in done) or done != sorted(done):
        errors.append(f"{where}: completion times must be in order and no later than the event")


def _realtime_truncated(walk: Walk, e: Event, where: str) -> None:
    walk.truncations.append(e)


BY_KIND: dict[str, Callable[[Walk, Event, str], None]] = {
    "user.vad_start": _user_event,
    "user.vad_end": _user_event,
    "user.transcript_interim": _user_interim,
    "user.transcript_final": _user_event,
    "llm.request": _llm_request,
    "llm.response": _llm_response,
    "realtime.truncated": _realtime_truncated,
    "memory.committed": _committed,
    "history.final": _items,
    "tts.synthesized": _tts_synthesized,
    "tool.called": _tool_called,
    "tool.returned": _tool_outcome,
    "tool.raised": _tool_outcome,
    "tool.cancelled": _tool_outcome,
    "http.requested": _http_requested,
    "http.client_closed": _http_client_closed,
    "effect.requested": _effect_requested,
    "effect.committed": _effect_outcome,
    "effect.deduplicated": _effect_outcome,
    "effect.failed": _effect_outcome,
    "effect.timed_out": _effect_timed_out,
    "playout.started": _playout_started,
    "playout.paused": _playout_paused_or_resumed,
    "playout.resumed": _playout_paused_or_resumed,
    "playout.finished": _playout_finished,
}


def check_references(walk: Walk) -> None:
    # A streaming utterance is recorded after its first audio, so playouts are resolved last.
    errors, synthesis = walk.errors, walk.synthesis
    played_stamps: set[int] = set()
    cut_stamps: set[int] = set()
    for e in walk.playouts:
        d, where = e["data"], locate(e["seq"], e)
        if e["kind"] == "playout.started":
            numbers = [] if d["utterance"] is None else [d["utterance"]]
        else:
            numbers = d["utterances"]
            played = d["words_played"]
            cut = d["word_cut"]
            stamps = [*played, *([cut] if cut is not None else [])]
            if (
                len(stamps) != len(set(stamps))
                or any(s in played_stamps for s in played)
                or (cut is not None and (cut in played_stamps or cut in cut_stamps))
            ):
                errors.append(f"{where}: one word stamp occurs more than once")
            played_stamps.update(played)
            cut_stamps.difference_update(played)
            if cut is not None:
                cut_stamps.add(cut)
            if any(walk.stamp_owner.get(stamp) not in numbers for stamp in stamps):
                errors.append(
                    f"{where}: a word played or cut belongs to none of the segment's utterances"
                )
        for number in numbers:
            if number not in synthesis:
                errors.append(f"{where}: utterance {number} was never synthesized")
            elif e["kind"] == "playout.started":
                said = synthesis[number]["data"]
                if e["t_us"] < said["started_us"] + said["ttfb_us"]:
                    errors.append(f"{where}: playout precedes the utterance's first audio")
    for e in walk.truncations:
        d, where = e["data"], locate(e["seq"], e)
        if d["call"] is not None and d["call"] not in walk.requests:
            errors.append(f"{where}: call {d['call']} was never requested")
        if d["utterance"] is not None and d["utterance"] not in synthesis:
            errors.append(f"{where}: utterance {d['utterance']} was never synthesized")
    for e, items in walk.contexts:
        _check_said(walk, e, items)


def _check_said(walk: Walk, e: Event, items: list[dict[str, Any]]) -> None:
    """What each message says was said names a reply, an utterance or a speech of the run."""
    where = locate(e["seq"], e)
    for index, item in enumerate(items):
        if item.get("type") != "message":
            continue
        at = 0
        for part in item.get("parts", ()):
            call, utterance = part["call"], part["utterance"]
            if (call is None) == (utterance is None):
                walk.errors.append(f"{where}: item {index} has a part with no call or utterance")
            elif call is not None and call not in walk.responses:
                walk.errors.append(f"{where}: item {index} names call {call}, which never answered")
            elif utterance is not None and utterance not in walk.synthesis:
                walk.errors.append(
                    f"{where}: item {index} names utterance {utterance}, never synthesized"
                )
            if not at <= part["from"] <= part["to"] <= len(item.get("text") or ""):
                walk.errors.append(
                    f"{where}: item {index} has a part outside its text or out of order"
                )
            at = part["to"]
        for speech in item.get("speeches", ()):
            if speech not in walk.delivered:
                walk.errors.append(f"{where}: item {index} holds speech {speech}, never delivered")
