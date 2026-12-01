"""Typed context accumulator shared by ``m2`` and ``m2_tools``."""

from __future__ import annotations

from dataclasses import dataclass, field

from .memory import Holds, Item
from .report import Finding
from .view import Event, Speech

TOOL_ITEMS = {"function_call": "call", "function_call_output": "result"}


@dataclass
class M2Context:
    """A model context or the final history, and what the M2 rules find in it."""

    label: str
    event: Event
    items: list[Item]
    delivered: list[Speech]  # the transcripts delivered before it was requested
    holds: Holds
    findings: list[Finding] = field(default_factory=list)
    unknown: list[tuple[str, str]] = field(default_factory=list)  # code, why not compared
    used: list[Event | None] = field(default_factory=list)
    window_cutoff_seq: int | None = None

    @property
    def present(self) -> set[int]:
        return self.holds.present

    def places(self, kind: str, call_id: str) -> list[int]:
        return [
            index
            for index, item in enumerate(self.items)
            if item["type"] == kind and item["call_id"] == call_id
        ]


__all__ = ["TOOL_ITEMS", "M2Context"]
