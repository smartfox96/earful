"""Wire the scripted services, observe the pipeline worker, and assemble ``RunPorts``."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, ClassVar

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    ErrorFrame,
    Frame,
    InterruptionFrame,
    LLMSummarizeContextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from ..core.backend import EffectBackend
from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..scripted.ceilings import cancel
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.activity import Observed
from ..scripted.parties.faults import FaultPlan
from ..scripted.parties.realtime import ScriptedRealtimeServer
from ..scripted.world import WorldOrigin
from . import pipeline as pipelines
from . import seams
from .case import Case, bot_context, effective_word_timestamps
from .clock import VirtualClock
from .config import _header
from .memory import Memory, summarize
from .pipeline import Ends
from .providers import (
    SAMPLE_RATE,
    ScriptedLLM,
    ScriptedSTT,
    ScriptedUser,
    StampedTTS,
)
from .sink import ClockedOutput
from .tools import ToolWitness


class Tap(FrameProcessor):
    """The framework's own account of the turn, at the end of the pipeline. Explanatory:
    recorded as ``fw.*`` events, which decide no verdict."""

    _NAMES: ClassVar[dict[type[Frame], str]] = {
        UserStartedSpeakingFrame: "user_turn_started",
        UserStoppedSpeakingFrame: "user_turn_stopped",
        BotStartedSpeakingFrame: "bot_started_speaking",
        BotStoppedSpeakingFrame: "bot_stopped_speaking",
        InterruptionFrame: "interruption",
    }

    def __init__(self, ledger: Ledger) -> None:
        super().__init__()
        self._ledger = ledger
        self.user_speaking = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        name = self._NAMES.get(type(frame))
        if name is not None and direction is FrameDirection.DOWNSTREAM:
            if isinstance(frame, (UserStartedSpeakingFrame, UserStoppedSpeakingFrame)):
                self.user_speaking = isinstance(frame, UserStartedSpeakingFrame)
            self._ledger.append("framework", f"fw.{name}")
        await self.push_frame(frame, direction)


# On the real clock a sleep ends late. An output with this much audio buffered plays on.
REAL_CLOCK_LATE_US = 20_000
# Pipecat names an audio context by a random id and a processor by a count kept per process.
_UNSTABLE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|(?<=#)\d+")


@dataclass
class ScriptedServices:
    """Earful's side of a run: the backend, the scripted user and recognizer, the model, the
    voice and the output."""

    backend: EffectBackend
    faults: FaultPlan
    origin: WorldOrigin
    witness: ToolWitness
    left: asyncio.Event  # set when the user hangs up
    user: ScriptedUser
    stt: ScriptedSTT
    model: ScriptedLLM
    voice: StampedTTS
    output: ClockedOutput


def build_scripted(
    case: Case, context: RunContext, *, allow_dynamic_tools: bool = False
) -> ScriptedServices:
    ledger, errors, virtual = context.ledger, context.errors, context.virtual
    faults = FaultPlan.from_run(context)
    origin = context.origin
    witness = ToolWitness(ledger, case.effects)
    left = context.disconnected
    user = ScriptedUser(
        ledger,
        case.timed_speeches,
        origin,
        left,
        start_secs=case.vad_start_secs,
        stop_secs=case.vad_stop_secs,
        early_eou=faults.early_eou,
        late_eou=faults.late_eou,
    )
    stt = ScriptedSTT(
        ledger,
        case.timed_speeches,
        origin,
        left,
        trailing_interim=faults.trailing_interim,
        revise=faults.revise,
    )
    model = ScriptedLLM(
        ledger,
        case.policy,
        errors,
        witness,
        ttft_us=faults.ttft_us,
        duration_us=faults.duration_us,
        faults=faults,
        allow_dynamic_tools=allow_dynamic_tools,
    )
    seams.wrap_missing_function_handler(model, model.note_missing_call)
    voice = StampedTTS(
        ledger,
        model.replies,
        seconds_per_letter=case.seconds_per_letter,
        ttfb=case.tts_ttfb,
        ttfb_us=faults.ttfb_us,
        synthesis_rate=case.tts_synthesis_rate,
        word_timestamps=effective_word_timestamps(case),
        drop_word_events=faults.drop_word_events,
        burst=faults.tts_burst,
        stall=faults.tts_stall,
        reconnect_delay=faults.reconnect_delay,
    )
    output = ClockedOutput(
        ledger,
        voice.table,
        late_us=0 if virtual else REAL_CLOCK_LATE_US,
        is_utterance_open=voice.is_utterance_open,
    )
    return ScriptedServices(
        context.backend, faults, origin, witness, left, user, stt, model, voice, output
    )


def attach_summary_guard(assistant: FrameProcessor, witness: ToolWitness) -> None:
    """Refuse manual ``LLMSummarizeContextFrame`` requests targeting an external model."""
    params = seams.aggregator_params(assistant)

    def _make_guard(process: Any) -> Any:
        async def guard_summary(frame: Frame, direction: FrameDirection) -> None:
            if isinstance(frame, LLMSummarizeContextFrame) and seams.external_summary_model(
                params, frame.config
            ):
                witness.refusal = (
                    "LLMSummarizeContextFrame uses its own summary model, "
                    "which Earful cannot script"
                )
                return
            await process(frame, direction)

        return guard_summary

    seams.wrap_process_frame(assistant, _make_guard)


def attach_pipeline_error(
    worker: PipelineWorker,
    witness: ToolWitness,
    ledger: Ledger,
    errors: list[str],
    reported: list[str],
) -> None:
    """Record processor exceptions and framework error frames on ``worker``."""

    def pipeline_error(_worker: PipelineWorker, frame: ErrorFrame) -> None:
        if any(exc is frame.exception for exc in witness.exceptions):
            return  # a tool raised: the witness has recorded it
        if frame.exception is not None or frame.fatal:
            message = _UNSTABLE.sub("#", frame.error)
            if frame.processor is not None:
                message = f"{type(frame.processor).__name__}: {message}"
            if message not in errors:
                errors.append(message)
            return
        # Something Pipecat says of itself, such as a voice that sent no audio in time.
        reported.append(frame.error)
        ledger.append(
            "framework",
            "fw.error",
            error=_UNSTABLE.sub("#", frame.error),
        )

    worker.add_event_handler("on_pipeline_error", pipeline_error)


def build_plan(
    case: Case, s: ScriptedServices, ledger: Ledger, errors: list[str]
) -> tuple[LLMContext, pipelines.Plan, dict[str, Any]]:
    """The bot's context, the pipeline as inspected, and the header of the run."""
    assert case.bot is not None
    model, witness = s.model, s.witness
    context = bot_context(case.bot, model)
    ends = Ends(s.user, s.stt, model, s.voice, s.output, context)
    timeouts = (case.user_speech_timeout, case.user_turn_stop_timeout)
    build = case.pipeline or pipelines.standard(*timeouts)
    plan = pipelines.inspect(build(ends), ends, *timeouts, own=case.pipeline is not None)
    # Manual summary frames reach this aggregator even when automatic summaries are off.
    attach_summary_guard(plan.assistant, witness)
    model.witness_tools(context.tools)
    if witness.refusal is not None:
        raise CaseRefused(witness.refusal)
    header = _header(case, witness.names, plan.options, word_timestamps=s.voice.word_timestamps)
    history = summarize(context.get_messages(), {}, None)
    if history:
        header["history"] = history
    model.listed = frozenset(witness.names)
    memory = Memory(context, errors, s.voice.spoken_for, ledger=ledger)
    memory.seed()
    memory.watch(plan.user, plan.assistant)
    model.memory = memory
    return context, plan, header


def make_worker(
    plan: pipelines.Plan,
    s: ScriptedServices,
    ledger: Ledger,
    errors: list[str],
    reported: list[str],
    virtual: bool,
) -> tuple[PipelineWorker, Tap]:
    """The worker that runs the pipeline. An error a processor raises is the run's, and one
    Pipecat reports of itself is recorded and counted in ``reported``."""
    tap = Tap(ledger)
    pipeline = Pipeline([*plan.processors, tap])
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(audio_out_sample_rate=SAMPLE_RATE),
        clock=VirtualClock() if virtual else None,
        enable_rtvi=False,
        enable_turn_tracking=False,
        idle_timeout_secs=None,
    )
    attach_pipeline_error(worker, s.witness, ledger, errors, reported)
    return worker, tap


def finish_callback(
    ended: asyncio.Future[Ended], ledger: Ledger
) -> Callable[[asyncio.Future[Any]], None]:
    """Done callback resolving ``ended`` when the runner task finishes."""

    def finished(task: asyncio.Future[Any]) -> None:
        if ended.done():
            return
        if task.cancelled():
            ended.set_result(Ended(ledger.now_us(), "cancelled"))
        elif task.exception() is not None:
            ended.set_exception(task.exception())  # type: ignore[arg-type]
        else:
            ended.set_result(Ended(ledger.now_us(), "the pipeline ended"))

    return finished


def worker_ports(
    *,
    case: Case,
    run: RunContext,
    s: ScriptedServices,
    worker: PipelineWorker,
    tap: Tap,
    header: dict[str, Any],
    start: Callable[[], Awaitable[asyncio.Future[Ended]]],
    disconnect: Callable[[], Awaitable[None]],
    history: Callable[[], FinalHistory],
    active_task: Callable[[], asyncio.Future[Any] | None],
    on_close_runner: Callable[[], Awaitable[None]] | None = None,
    rt_server: ScriptedRealtimeServer | None = None,
) -> RunPorts:
    """Assemble ``RunPorts`` shared across direct ``bot=`` and ``entrypoint=`` Pipecat runs."""

    async def drain() -> None:
        await worker.queue_frame(EndFrame())

    async def close() -> None:
        task = active_task()
        if task is not None and not task.done():
            await worker.cancel()
            if on_close_runner is not None:
                await on_close_runner()
            await asyncio.wait({task}, timeout=case.drain_timeout)
            if not task.done():
                cancel(task)
                if not run.errors:
                    run.errors.append(f"the pipeline did not stop within {case.drain_timeout:g} s")
        run.stamp_errors = s.output.stamp_errors

    tail: dict[str, Any] = {
        "the pipeline holds the user's turn open": Observed(lambda: tap.user_speaking),
        "the output is playing": Observed(lambda: s.output.playing),
    }
    if rt_server is not None:
        input_sched: Any = rt_server.schedule
        parties: dict[str, Any] = {
            "the scripted user is still to speak": rt_server.schedule,
            "the realtime model is answering": rt_server.activity,
            **tail,
        }
    else:
        input_sched = s.stt.script
        parties = {
            "the scripted user is still to speak": s.stt.script,
            "the scripted user is speaking": s.user.activity,
            "the model is answering": s.model.activity,
            "the voice is synthesizing": s.voice.activity,
            **tail,
        }

    return RunPorts(
        config=lambda: header,
        start=start,
        input=input_sched,
        parties=parties,
        running=s.witness.running,
        drain=drain,
        disconnect=disconnect,
        history=history,
        close=close,
        playout_progress=lambda: s.output.progress,
    )
