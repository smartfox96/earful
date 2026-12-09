"""Declarative L1 fault budget and obligation rules."""

from __future__ import annotations

from .view import ModelCall, Speech, Spoken, View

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
    """Extra EOU time added to ``speech`` by declared turn faults (such as ``turn.late_eou``)."""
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
    return total


__all__ = [
    "L1_FAULT_EFFECTS",
    "call_cancelled_empty",
    "call_fault_us",
    "fault_end_us",
    "reconnect_fault_us",
    "turn_fault_us",
    "utterance_fault_us",
]
