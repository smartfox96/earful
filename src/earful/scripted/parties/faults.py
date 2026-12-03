"""Typed provider delay and fault plan resolved once per run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..kernel.run import RunContext


def _int_faults(raw: dict[int, int | None]) -> dict[int, int]:
    return {nth: us for nth, us in raw.items() if us is not None}


@dataclass(frozen=True)
class FaultPlan:
    """Declared provider delays and faults for one run, resolved once from ``RunContext``."""

    ttft_us: dict[int, int] = field(default_factory=dict)
    duration_us: dict[int, int] = field(default_factory=dict)
    ttfb_us: dict[int, int] = field(default_factory=dict)
    early_eou: dict[int, int] = field(default_factory=dict)
    late_eou: dict[int, int] = field(default_factory=dict)
    trailing_interim: dict[int, int] = field(default_factory=dict)
    revise: dict[int, int] = field(default_factory=dict)
    llm_stall: dict[int, int] = field(default_factory=dict)
    llm_cancelled_stream: dict[int, int | None] = field(default_factory=dict)
    llm_tool_only: frozenset[int] = field(default_factory=frozenset)
    drop_word_events: dict[int, int | None] = field(default_factory=dict)
    tts_burst: frozenset[int] = field(default_factory=frozenset)
    tts_stall: dict[int, int] = field(default_factory=dict)
    reconnect_delay: dict[int, int] = field(default_factory=dict)
    http_connection_reset: dict[int, int | None] = field(default_factory=dict)

    @classmethod
    def from_run(cls, context: RunContext) -> FaultPlan:
        """Build the run's provider delay and fault plan from ``context``."""
        return cls.from_declared(context.declared_us, context.declared_faults)

    @classmethod
    def from_declared(
        cls,
        declared_us: Callable[[str], dict[int, int]],
        declared_faults: Callable[[str], dict[int, int | None]],
    ) -> FaultPlan:
        return cls(
            ttft_us=dict(declared_us("llm.ttft")),
            duration_us=dict(declared_us("llm.duration")),
            ttfb_us=dict(declared_us("tts.ttfb")),
            early_eou=_int_faults(declared_faults("turn.early_eou")),
            late_eou=_int_faults(declared_faults("turn.late_eou")),
            trailing_interim=_int_faults(declared_faults("stt.trailing_interim")),
            revise=_int_faults(declared_faults("stt.revise")),
            llm_stall=_int_faults(declared_faults("llm.stall")),
            llm_cancelled_stream=dict(declared_faults("llm.cancelled_stream")),
            llm_tool_only=frozenset(declared_faults("llm.tool_only")),
            drop_word_events=dict(declared_faults("tts.drop_word_events")),
            tts_burst=frozenset(declared_faults("tts.burst")),
            tts_stall=_int_faults(declared_faults("tts.stall")),
            reconnect_delay=_int_faults(declared_faults("tts.reconnect_delay")),
            http_connection_reset=dict(declared_faults("http.connection_reset")),
        )


__all__ = ["FaultPlan"]
