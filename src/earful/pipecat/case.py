"""Pipecat application and pipeline options."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import LLMService

from ..scripted.case import (
    Application,
    DrainOptions,
)
from ..scripted.case import Case as ScriptedCase
from ..scripted.clock_models import ClockPatchReport
from ..scripted.result import RunEvidence
from . import pipeline as pipelines


def bot_context(
    bot: Callable[..., Any], model: LLMService, *args: Any, **kwargs: Any
) -> LLMContext:
    result = bot(model, *args, **kwargs)
    if inspect.iscoroutine(result):
        result.close()
        raise ValueError(
            "bot must be synchronous and return an LLMContext; it returned a coroutine"
        )
    if not isinstance(result, LLMContext):
        raise ValueError(f"bot must return an LLMContext, got {type(result).__name__}")  # noqa: TRY004
    return result


@dataclass
class BotFactory(Application):
    bot: Callable[[LLMService], LLMContext] | None = None


@dataclass
class PipelineOptions:
    vad_start_secs: float = 0.2  # Pipecat's VADParams.start_secs
    vad_stop_secs: float = 0.2  # Pipecat's VADParams.stop_secs
    tts_word_timestamps: bool | None = None  # whether the voice says when each word starts
    user_speech_timeout: float = 0.6  # SpeechTimeoutUserTurnStopStrategy
    user_turn_stop_timeout: float = 5.0  # LLMUserAggregatorParams


@dataclass
class Case(DrainOptions, PipelineOptions, ScriptedCase, BotFactory):
    """A scenario for a Pipecat bot. Supply either ``bot`` (handed the model service,
    registering functions and returning ``LLMContext``) or ``entrypoint`` (an unmodified
    async ``run_bot(transport, runner_args)`` callable or ``module:function`` reference)."""

    # The application's processors in order, around Earful's ends. None: the standard seven.
    pipeline: pipelines.Build | None = None
    entrypoint: Callable[..., Any] | str | None = None
    runner_args_body: dict[str, Any] = field(default_factory=dict)
    session_id: str = "earful-session"

    def check(self, seed: int = 0) -> None:
        """Raise ``ValueError`` for a scenario that contradicts itself."""
        from .harness import validate

        validate(self, seed)


@dataclass
class RunResult(RunEvidence):
    """A run with Pipecat clock and output diagnostics."""

    versions: dict[str, str]
    clock: ClockPatchReport
    stamp_errors: int
    executor_calls: int | None
    harness_errors: list[str]
    framework_warnings: list[str]
    invalid: list[str]


def effective_word_timestamps(case: Case) -> bool:
    """Resolve the initial scripted voice setting before any application voice is known."""
    if case.tts_word_timestamps is None:
        return case.entrypoint is None
    return case.tts_word_timestamps
