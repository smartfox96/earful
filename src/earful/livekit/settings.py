"""What the LiveKit adapter does with each setting an application makes (see
``earful.scripted.settings``). An entrypoint's settings; an ``agent=`` case sets its own."""

from __future__ import annotations

from ..scripted.settings import CARRIED, OVERRIDDEN, REFUSED, Setting

SETTINGS = (
    Setting("an AgentSession's stt, llm, tts or vad", OVERRIDDEN, "substituted.<role>"),
    Setting("an Agent's own stt, llm, tts or vad", OVERRIDDEN, "substituted.<Agent>.<role>"),
    Setting("a turn detector model", OVERRIDDEN, "substituted.turn_detection"),
    Setting(
        "a turn detector set with update_options during the run",
        OVERRIDDEN,
        "app.config_changed substituted.turn_detection",
    ),
    Setting("turn_detection='manual'", REFUSED, "the run's refusal"),
    Setting("an interruption mode other than 'vad'", OVERRIDDEN, "substituted.interruption.mode"),
    Setting(
        "a realtime session's turn_handling, but its turn detection and interruption mode",
        CARRIED,
        "session",
    ),
    Setting(
        "endpointing, interruption timing, allow_interruptions and preemptive_generation",
        CARRIED,
        "session, session.extra_options",
    ),
    Setting(
        "Case session_kwargs, allow_interruptions or preemptive_generation with entrypoint=",
        REFUSED,
        "ValueError from Case.check",
    ),
    Setting("a tool that awaits session.aclose()", REFUSED, "the run's refusal"),
)

__all__ = ["SETTINGS"]
