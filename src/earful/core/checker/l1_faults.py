"""Declarative L1 fault budget and obligation rules."""

from __future__ import annotations

from collections.abc import Iterable

from ..semantic_vad import semantic_vad_wait_us
from .view import ModelCall, Speech, Spoken, ToolInvocation, View

# How each injected fault affects L1's budget or obligation:
#   "call": adds injected us to the matching model call (by nth = call)
#   "turn": adds injected us to the matching user turn (by nth = speech index + 1)
#   "utterance": adds injected us to the matching utterance's audio budget
#   "reconnect": adds injected us to a reply synthesized after the reconnect
#   "reply": a model call left empty by this fault owes no reply
#   "ends": ends the conversation at its injection instant (like hangup)
L1_FAULT_EFFECTS: dict[str, str] = {
    "llm.stall": "call",
    "turn.late_eou": "turn",
    "tts.stall": "utterance",
    "tts.reconnect_delay": "reconnect",
    "llm.cancelled_stream": "reply",
    "session.close_with_write_pending": "ends",
}


def fault_end_us(view: View) -> int | None:
    """Earliest instant at which a declared lifecycle fault ended the session."""
    ends = [
        int(e["t_us"])
        for e in view.faults_injected
        if L1_FAULT_EFFECTS.get(e["data"]["of"]) == "ends"
    ]
    return min(ends, default=None)


def call_fault_us(view: View, call_num: int) -> int:
    """Extra duration added to model call ``call_num`` by declared call faults."""
    return sum(
        int(e["data"]["us"] or 0)
        for e in view.faults_injected
        if L1_FAULT_EFFECTS.get(e["data"]["of"]) == "call" and e["data"]["nth"] == call_num
    )


def call_cancelled_empty(view: View, call_num: int) -> bool:
    """Whether a reply-cancelling fault (e.g. ``llm.cancelled_stream``) hit ``call_num``."""
    return any(
        L1_FAULT_EFFECTS.get(e["data"]["of"]) == "reply" and e["data"]["nth"] == call_num
        for e in view.faults_injected
    )


def utterance_fault_us(view: View, utterance: int) -> int:
    """Extra playout delay added to ``utterance`` by declared utterance faults."""
    return sum(
        int(e["data"]["us"] or 0)
        for e in view.faults_injected
        if L1_FAULT_EFFECTS.get(e["data"]["of"]) == "utterance" and e["data"]["nth"] == utterance
    )


def reconnect_fault_us(view: View, speech: Speech, item: Spoken) -> int:
    """Extra TTS reconnect delay incurred while starting ``item``."""
    start_seq = item.born["seq"] if item.call is not None else speech.delivery["seq"]
    playout = view.playouts.get(item.key)
    ends = [s.started["seq"] for s in playout.segments if s.started is not None] if playout else []
    if item.parts:
        ends.append(item.parts[0].event["seq"])
    end_seq = min(ends) if ends else view.end["seq"]
    return sum(
        int(e["data"]["us"] or 0)
        for e in view.faults_injected
        if L1_FAULT_EFFECTS.get(e["data"]["of"]) == "reconnect" and start_seq < e["seq"] <= end_seq
    )


def turn_fault_us(view: View, speech: Speech, chain: list[ModelCall]) -> int:
    """Extra EOU time added to ``speech`` by declared turn faults or semantic VAD."""
    first_call_t = chain[0].request["t_us"] if chain else None
    seen: set[int] = set()
    total = 0
    for e in view.faults_injected:
        if L1_FAULT_EFFECTS.get(e["data"]["of"]) != "turn":
            continue
        matches = e["data"]["nth"] == speech.index + 1 or (
            first_call_t is not None and speech.end <= e["t_us"] <= first_call_t
        )
        if matches and e["seq"] not in seen:
            seen.add(e["seq"])
            total += int(e["data"]["us"] or 0)
    clock_t = max(speech.end, speech.delivery["t_us"]) if speech.final is not None else speech.end
    extra_opts = view.session_at(clock_t).get("extra_options")
    rt_td = extra_opts.get("realtime_turn_detection") if isinstance(extra_opts, dict) else None
    if isinstance(rt_td, dict) and rt_td.get("type") == "semantic_vad":
        sem_us = semantic_vad_wait_us(speech.transcript, str(rt_td.get("eagerness", "auto")))
        total += max(0, sem_us - view.end_of_turn_us_at(clock_t))
    return total


def union_us(intervals: Iterable[tuple[int, int]]) -> int:
    """Total duration in microseconds of the union of half-open intervals ``(start, end)``."""
    ordered = sorted((lo, hi) for lo, hi in intervals if hi > lo)
    if not ordered:
        return 0
    total = 0
    cur_lo, cur_hi = ordered[0]
    for lo, hi in ordered[1:]:
        if lo <= cur_hi:
            cur_hi = max(cur_hi, hi)
        else:
            total += cur_hi - cur_lo
            cur_lo, cur_hi = lo, hi
    return total + (cur_hi - cur_lo)


def tool_wait_us(view: View, ran: list[ToolInvocation]) -> int:
    """Total external backend/HTTP wait across ``ran`` in one round: parallel writes merge by
    interval union, unawaited background writes clip at tool completion, and HTTP server wait
    faults (``backend.drop``, ``backend.stall``, ``http.connection_reset``/``aborted``) credit
    the interval the tool actually waited."""
    if not ran:
        return 0
    client_closed: dict[int, int] = {
        int(e["data"]["request"]): int(e["t_us"])
        for e in view.events
        if e["kind"] == "http.client_closed"
    }
    http_faults: dict[int, tuple[int, int | None]] = {
        int(e["data"]["nth"]): (int(e["t_us"]), e["data"].get("us"))
        for e in view.faults_injected
        if e["data"]["of"] in ("http.connection_reset", "http.connection_aborted")
    }
    backend_faults: dict[int, tuple[str, int | None]] = {
        int(f["nth"]): (str(f["of"]), f.get("us"))
        for f in view.scenario.get("faults", ())
        if str(f.get("of", "")).startswith("backend.")
    }
    intervals: list[tuple[int, int]] = []
    for t in ran:
        t_start = int(t.called["t_us"])
        t_end = int(t.outcome["t_us"]) if t.outcome is not None else int(view.end["t_us"])
        t_end_seq = int(t.outcome["seq"]) if t.outcome is not None else int(view.end["seq"])
        http_with_effect: set[int] = set()
        for e in view.effects.values():
            if e.requested["data"]["tool"] != t.tool:
                continue
            req_t = int(e.requested["t_us"])
            http_raw = e.requested["data"].get("http")
            http_num = int(http_raw) if isinstance(http_raw, int) else None
            if http_num is not None:
                http_with_effect.add(http_num)
            if e.timed_out is not None:
                intervals.append(
                    (max(t_start, req_t), min(t_end, req_t + int(e.timed_out["data"]["after_us"])))
                )
                continue
            lat_us = int(e.requested["data"]["latency_us"])
            settled = e.outcome is not None and int(e.outcome["seq"]) < t_end_seq
            default_end = req_t + lat_us if settled else min(t_end, req_t + lat_us)
            if http_num is not None:
                closed_t = client_closed.get(http_num)
                fault_info = http_faults.get(http_num)
                decl_fault = backend_faults.get(e.request)
                if closed_t is not None and closed_t <= t_end:
                    end_t = closed_t
                elif fault_info is not None:
                    inj_t, wait_us = fault_info
                    end_t = min(t_end, max(inj_t, req_t + int(wait_us or 0)))
                elif decl_fault is not None and decl_fault[0] == "backend.drop":
                    end_t = min(t_end, req_t + int(decl_fault[1] or 0))
                elif decl_fault is not None and decl_fault[0] == "backend.stall":
                    end_t = t_end
                else:
                    end_t = default_end
                intervals.append((max(t_start, req_t), end_t))
            else:
                intervals.append((req_t, default_end))
        for http_num, req_ev in view.http_requests.items():
            if req_ev["data"].get("tool") != t.tool or http_num in http_with_effect:
                continue
            req_t = int(req_ev["t_us"])
            if http_num in http_faults:
                inj_t, wait_us = http_faults[http_num]
                end_t = min(t_end, max(inj_t, req_t + int(wait_us or 0)))
                intervals.append((max(t_start, req_t), end_t))
            elif http_num in client_closed:
                intervals.append((max(t_start, req_t), min(t_end, client_closed[http_num])))
    return union_us(intervals)


__all__ = [
    "L1_FAULT_EFFECTS",
    "call_cancelled_empty",
    "call_fault_us",
    "fault_end_us",
    "reconnect_fault_us",
    "tool_wait_us",
    "turn_fault_us",
    "union_us",
    "utterance_fault_us",
]
