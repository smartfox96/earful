"""Human-readable labels for canonical checker predicates."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .contracts import DECLARED

if TYPE_CHECKING:
    from ..predicate import Predicate

RULE_LABELS: dict[str, str] = {
    "A1/rule": "Write after cancellation",
    "A1/in-flight": "In-flight write committed after cancellation",
    "A2/rule": "Duplicate side effect",
    "A3/rule": "Uncommitted confirmation",
    "M1/rule 1": "Mismatched reply text in memory",
    "M1/rule 2": "Heard speech missing from memory",
    "M1/rule 3": "Unplayed speech saved in memory",
    "M1/rule 4": "Unheard speech in memory",
    "M1/rule 5": "Wrong interrupted flag in memory",
    "M2/rule a": "Corrupted or duplicate user turn",
    "M2/rule b": "Dropped user turn",
    "M2/rule c": "Corrupted or duplicate assistant turn",
    "M2/rule d": "Missing or altered tool result in context",
    "M2/rule e": "Conversation items out of order",
    "M2/rule f": "Invalid tool call or result item",
    "L1/milestone 3": "No reply within time budget",
    "L1/stalled": "Session stalled before settling",
    "L2/rule a": "Slow barge-in stop",
    "L2/rule b": "Spoke over user turn",
}

_LOSS_CODES = {
    "outside-backend": "Tool wrote outside backend",
    "undeclared-context-transform": "Undeclared context edit",
    "tool-unwitnessed": "Unwitnessed tool call",
    "work-pending": "Background work still running",
    "handoff-context": "Unattributed handoff context",
    "history-before-playout": "History read before playout ended",
    "word-start-unknown": "Claim word start unknown",
    "no-stable-text": "Non-deterministic tool result text",
    "redacted-reply": "Redaction erased reply prefix",
    "http-write-order": "Ambiguous same-instant HTTP write",
}

LOST_LABELS: dict[str, str] = {
    f"{name}/{code}": _LOSS_CODES[code]
    for name, contract in DECLARED.items()
    for code in contract.codes
    if code in _LOSS_CODES
}


def contract_title(name: str) -> str:
    """Return the title of a contract or a group of custom checks."""
    contract = DECLARED.get(name)
    if contract is not None:
        return contract.title
    return {"expect": "Custom expectations", "METAMORPHIC": "Metamorphic relations"}.get(name, "")


def label_of(predicate: Predicate | str) -> str:
    """Return a presentation label, or an empty string for unknown text."""
    text = str(predicate)
    if text.startswith("expect/"):
        return "Custom expectation"
    if text.startswith("METAMORPHIC/"):
        return "Metamorphic relation"
    return RULE_LABELS.get(text) or LOST_LABELS.get(text) or _LOSS_CODES.get(text, "")


def labeled(predicate: Predicate | str) -> str:
    label = label_of(predicate)
    return f"{predicate} ({label})" if label else str(predicate)
