"""LiveKit application options and run diagnostics."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import livekit.agents as lk

from ..scripted.case import Application, DrainOptions
from ..scripted.case import Case as ScriptedCase
from ..scripted.clock_models import ClockPatchReport
from ..scripted.result import RunEvidence
from . import options, seams
from .sink import ClockedSink


@dataclass
class AgentFactory(Application):
    agent: Callable[[], lk.Agent] | None = None


@dataclass
class SessionOptions:
    vad_min_speech: float = 0.05
    vad_min_silence: float = 0.5
    sink_can_pause: bool = True
    min_interruption_duration: float = 0.5
    false_interruption_timeout: float = 2.0
    allow_interruptions: bool = True
    preemptive_generation: bool = True
    min_endpointing_delay: float = 0.5
    max_endpointing_delay: float = 6.0


@dataclass
class Case(DrainOptions, SessionOptions, ScriptedCase, AgentFactory):
    """Everything that defines a run: the same case and seed give the same ledger.
    Supply either ``agent`` (a no-arg factory returning an ``Agent``) or ``entrypoint``
    (an async ``entrypoint(ctx)`` callable or ``module:function`` reference)."""

    entrypoint: Any = None
    prewarm: Callable[[Any], Any] | str | None = None
    room_name: str = "earful-room"
    room_metadata: str = ""
    job_metadata: str = ""
    participant_identity: str = "caller"
    participant_metadata: str = ""
    participant_attributes: dict[str, str] = field(default_factory=dict)
    participant_kind: int | None = None
    sink: type[ClockedSink] = ClockedSink  # a faulty output is a subclass
    # Further AgentSession options, of those ``options.PASSED`` names.
    session_kwargs: dict[str, Any] = field(default_factory=dict)
    # LiveKit agent-factory cases run with scripted turns. The report states that scope.
    scripted_turns: bool = True

    def check(self, seed: int = 0) -> None:
        """Raise ``ValueError`` for a scenario that contradicts itself."""
        options.refuse_session_kwargs(self.session_kwargs)
        if self.prewarm is not None and self.entrypoint is None:
            raise ValueError("prewarm requires Case(entrypoint=...)")
        if self.prewarm is not None and not (
            callable(self.prewarm) or isinstance(self.prewarm, str)
        ):
            raise ValueError(
                "prewarm must be a function or module:function reference; "
                f"got {type(self.prewarm).__name__}"
            )
        if self.agent is not None and self.entrypoint is not None:
            raise ValueError("pass either agent or entrypoint, not both")
        if self.agent is None and self.entrypoint is None:
            raise ValueError("Case requires either agent=... or entrypoint=...")
        if self.agent is not None and not callable(self.agent):
            raise ValueError(
                "agent is called once for each run and returns the agent, so it is a class or "
                f"a function; got an object of {type(self.agent).__name__}. Write "
                f"agent=lambda: {type(self.agent).__name__}(...)"
            )
        if self.entrypoint is not None and (unused := self._entrypoint_options()):
            raise ValueError(
                f"{', '.join(unused)}: an entrypoint builds its own AgentSession, which never "
                "sees these; set them on that session"
            )
        if self.entrypoint is not None and not (
            callable(self.entrypoint)
            or isinstance(self.entrypoint, str)
            or seams.is_server_or_options(self.entrypoint)
        ):
            raise ValueError(
                "entrypoint must be an async function, AgentServer/WorkerOptions, or "
                f"module:function reference; got {type(self.entrypoint).__name__}"
            )
        from .scenario import INLINE, describe

        describe(self, INLINE, seed)

    def _entrypoint_options(self) -> list[str]:
        """The options set here that only a session Earful builds would take."""
        given = {
            "session_kwargs": bool(self.session_kwargs),
            "allow_interruptions=False": not self.allow_interruptions,
            "preemptive_generation=False": not self.preemptive_generation,
        }
        return [name for name, set_here in given.items() if set_here]


@dataclass
class RunResult(RunEvidence):
    """A run with the LiveKit clock and output diagnostics."""

    versions: dict[str, str]
    clock: ClockPatchReport
    stamp_errors: int
    executor_calls: int | None
    underruns: int
    harness_errors: list[str]
    framework_warnings: list[str]
    invalid: list[str]
