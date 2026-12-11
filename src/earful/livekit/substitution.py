"""Provider and turn-detector description, refusal, and substitution on LiveKit."""

from __future__ import annotations

import asyncio
from typing import Any

import livekit.agents as lk
from livekit.agents.utils import is_given

from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..core.timebase import to_seconds
from . import seams
from .case import Case


class ScriptedTurnDetector:
    """Deterministic end-of-turn detector satisfying ``livekit.agents.voice.turn._TurnDetector``."""

    def __init__(
        self,
        probability: float = 1.0,
        threshold: float = 0.5,
        *,
        ledger: Ledger | None = None,
        early_eou: dict[int, int] | None = None,
        late_eou: dict[int, int] | None = None,
    ) -> None:
        self._probability, self._threshold, self._ledger = probability, threshold, ledger
        self._early, self._late, self._calls = dict(early_eou or {}), dict(late_eou or {}), 0

    @property
    def model(self) -> str:
        return "earful-scripted"

    @property
    def provider(self) -> str:
        return "earful"

    async def unlikely_threshold(self, language: Any = None) -> float | None:
        return self._threshold

    async def supports_language(self, language: Any = None) -> bool:
        return True

    async def predict_end_of_turn(self, chat_ctx: Any, *, timeout: float | None = None) -> float:
        self._calls += 1
        if self._calls in self._early:
            us = self._early[self._calls]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.early_eou", nth=self._calls, us=us
                )
            return 1.0
        if self._calls in self._late:
            us = self._late[self._calls]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.late_eou", nth=self._calls, us=us
                )
            if us > 0:
                delay_s = to_seconds(us)
                if timeout is not None:
                    delay_s = min(delay_s, timeout * 0.9)
                await asyncio.sleep(delay_s)
            return 1.0
        return self._probability


def describe_provider(value: Any) -> str:
    """Exact runtime class (and model identifier if available) of a substituted provider."""
    if isinstance(value, str):
        return value
    cls = type(value)
    name = f"{cls.__module__}.{cls.__qualname__}"
    model = seams.provider_model(value)
    return f"{name}({model})" if model else name


def check_not_realtime(provider: Any, where: str) -> None:
    """Refuse RealtimeModel instances or realtime model strings by exact runtime class."""
    if seams.is_realtime_model(provider):
        cls = type(provider)
        raise CaseRefused(
            f"{where}: {cls.__module__}.{cls.__qualname__} is a speech-to-speech model. "
            "Earful runs a separate recognizer, model and voice."
        )
    if isinstance(provider, str) and "realtime" in provider.lower():
        raise CaseRefused(
            f"{where}: {provider!r} is a speech-to-speech model. "
            "Earful runs a separate recognizer, model and voice."
        )


def substitute_agent_providers(
    agent: lk.Agent,
    substituted: dict[str, str],
    turn_detector: ScriptedTurnDetector,
    *,
    allow_realtime: bool = True,
) -> bool:
    """Inspect and substitute any provider or turn-detector overrides set directly on ``agent``.
    Returns True if the agent declared a realtime speech-to-speech model."""
    label = type(agent).__name__
    saw_realtime = False
    for option in ("stt", "vad", "llm", "tts"):
        try:
            value = seams.agent_option(agent, option)
        except ValueError:
            continue
        if not is_given(value) or value is None:
            continue
        if option == "llm" and seams.is_realtime_model(value):
            if not allow_realtime:
                check_not_realtime(value, f"{label}.llm")
            saw_realtime = True
            substituted[f"{label}.realtime_model"] = describe_provider(value)
        else:
            substituted[f"{label}.{option}"] = describe_provider(value)
        seams.clear_agent_provider(agent, option)
    handling = seams.turn_handling(agent)
    td = handling.get("turn_detection") if isinstance(handling, dict) else None
    if is_given(td) and td == "manual":
        raise CaseRefused(
            f"{label} sets turn_detection='manual': Earful scripts the VAD, and runs "
            "only the framework's default on it (None or 'vad')"
        )
    if is_given(td) and td not in (None, "vad") and not isinstance(td, ScriptedTurnDetector):
        substituted[f"{label}.turn_detection"] = describe_provider(td)
        seams.set_agent_turn_detector(agent, turn_detector)
    return saw_realtime


def _vad_interruption(given: Any, substituted: dict[str, str]) -> dict[str, Any]:
    """The application's interruption options with the mode Earful runs: the VAD's."""
    options = dict(given) if isinstance(given, dict) else {}
    if options.get("mode") not in (None, "vad"):
        substituted["interruption.mode"] = str(options["mode"])
    return {**options, "mode": "vad"}


def realtime_turn_handling(
    case: Case, kwargs: dict[str, Any], substituted: dict[str, str]
) -> dict[str, Any]:
    """A realtime session's turn handling: the application's, with turns detected by the
    realtime model and interruptions by the VAD. Takes the old-style keywords from ``kwargs``."""
    given = kwargs.pop("turn_handling", None)
    handling = dict(given) if isinstance(given, dict) else {}
    kwargs.pop("turn_detection", None)
    interruption = _vad_interruption(handling.get("interruption"), substituted)
    for name, keyword, default in (
        ("enabled", "allow_interruptions", True),
        ("min_duration", "min_interruption_duration", case.min_interruption_duration),
        (
            "false_interruption_timeout",
            "false_interruption_timeout",
            case.false_interruption_timeout,
        ),
    ):
        interruption[name] = kwargs.pop(keyword, interruption.get(name, default))
    return {**handling, "turn_detection": "realtime_llm", "interruption": interruption}


def substitute_session_kwargs(
    case: Case,
    kwargs: dict[str, Any],
    substituted: dict[str, str],
    turn_detector: ScriptedTurnDetector,
) -> None:
    """Record substituted session providers and normalize turn-handling kwargs in place."""
    if "llm" in kwargs and is_given(kwargs["llm"]) and kwargs["llm"] is not None:
        substituted["llm"] = describe_provider(kwargs["llm"])
    for opt in ("stt", "tts", "vad"):
        if opt in kwargs and is_given(kwargs[opt]) and kwargs[opt] is not None:
            substituted[opt] = describe_provider(kwargs[opt])

    given = kwargs.get("turn_handling")
    if isinstance(given, dict):
        th = dict(given)
        td = th.get("turn_detection", seams.NOT_GIVEN)
        if is_given(td) and td == "manual":
            raise CaseRefused(
                "AgentSession sets turn_detection='manual': Earful scripts the VAD, and runs "
                "only the framework's default on it (None or 'vad')"
            )
        if is_given(td) and td not in (None, "vad") and not isinstance(td, ScriptedTurnDetector):
            substituted["turn_detection"] = describe_provider(td)
            th["turn_detection"] = turn_detector
        elif not is_given(td):
            th["turn_detection"] = None
        interruption = th.get("interruption")
        if isinstance(interruption, dict) or interruption is None:
            th["interruption"] = _vad_interruption(interruption, substituted)
        kwargs["turn_handling"] = th
        return

    td = kwargs.pop("turn_detection", seams.NOT_GIVEN)
    if is_given(td) and td == "manual":
        raise CaseRefused(
            "AgentSession sets turn_detection='manual': Earful scripts the VAD, and runs "
            "only the framework's default on it (None or 'vad')"
        )
    if is_given(td) and td not in (None, "vad") and not isinstance(td, ScriptedTurnDetector):
        substituted["turn_detection"] = describe_provider(td)
        resolved_td: Any = turn_detector
    else:
        resolved_td = None if not is_given(td) else td
    th_opts: dict[str, Any] = {
        "turn_detection": resolved_td,
        "interruption": lk.InterruptionOptions(
            enabled=kwargs.pop("allow_interruptions", True),
            mode="vad",
            min_duration=kwargs.pop("min_interruption_duration", case.min_interruption_duration),
            false_interruption_timeout=kwargs.pop(
                "false_interruption_timeout", case.false_interruption_timeout
            ),
        ),
    }
    if "min_endpointing_delay" in kwargs or "max_endpointing_delay" in kwargs:
        th_opts["endpointing"] = lk.EndpointingOptions(
            min_delay=kwargs.pop("min_endpointing_delay", case.min_endpointing_delay),
            max_delay=kwargs.pop("max_endpointing_delay", case.max_endpointing_delay),
        )
    if "preemptive_generation" in kwargs:
        pg = kwargs.pop("preemptive_generation")
        th_opts["preemptive_generation"] = pg if isinstance(pg, dict) else {"enabled": bool(pg)}
    kwargs["turn_handling"] = th_opts


__all__ = [
    "ScriptedTurnDetector",
    "check_not_realtime",
    "describe_provider",
    "realtime_turn_handling",
    "substitute_agent_providers",
    "substitute_session_kwargs",
]
