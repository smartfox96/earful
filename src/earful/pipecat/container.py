"""In-memory Pipecat execution container: VirtualEnv, VirtualTransport, FakeRunnerArguments,
ScriptedTurnAnalyzer, and in-place pipeline service virtualization."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from pipecat.audio.turn.base_turn_analyzer import (
    BaseTurnAnalyzer,
    BaseTurnParams,
    EndOfTurnState,
)
from pipecat.frames.frames import Frame
from pipecat.pipeline.pipeline import Pipeline, PipelineSink, PipelineSource
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMAssistantAggregator,
    LLMUserAggregator,
)
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.services.llm_service import LLMService
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.transports.base_transport import BaseTransport
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)

from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..core.timebase import to_seconds, to_us
from ..scripted.env import VIRTUAL_ENV_DEFAULTS, VirtualEnv
from ..scripted.settings import Replaced, substituted
from . import seams
from .pipeline import format_start_strategy, pipeline_shape
from .providers import ScriptedLLM, ScriptedSTT, ScriptedUser, StampedTTS
from .sink import ClockedOutput


class VirtualClient(dict[str, Any]):
    """Client/participant payload supporting both dict-key and attribute access."""

    def __init__(self, client_id: str, session_id: str) -> None:
        super().__init__(
            id=client_id,
            client_id=client_id,
            session_id=session_id,
            user_name="caller",
            info={"userName": "caller", "sessionId": session_id},
        )

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


@dataclass
class FakeRunnerArguments(RunnerArguments):
    """Virtual ``RunnerArguments`` passed to unmodified ``run_bot(transport, runner_args)``."""

    transport_type: str = field(default="virtual", kw_only=True)


class VirtualTransport(BaseTransport):
    """In-memory ``BaseTransport`` backed by Earful's ``ScriptedUser`` and ``ClockedOutput``."""

    _EVENTS = (
        "on_client_connected",
        "on_client_disconnected",
        "on_app_message",
        "on_first_participant_joined",
        "on_participant_left",
        "on_client_ready",
    )

    def __init__(
        self,
        user: ScriptedUser,
        output: ClockedOutput,
        *,
        session_id: str = "earful-session",
        client_id: str = "virtual-client",
    ) -> None:
        super().__init__(name="EarfulVirtualTransport")
        self._user = user
        self._output = output
        self._client = VirtualClient(client_id, session_id)
        for name in self._EVENTS:
            seams.register_transport_event(self, name, sync=True)

    def input(self) -> FrameProcessor:
        return self._user

    def output(self) -> FrameProcessor:
        return self._output

    def get_client_id(self, client: Any) -> str:
        return seams.client_id(client, self._client["id"])

    async def capture_participant_transcription(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    async def capture_participant_audio(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    async def fire_connected(self) -> None:
        await seams.call_event(self, "on_client_connected", self._client)
        await seams.call_event(self, "on_first_participant_joined", self._client)

    async def fire_disconnected(self) -> None:
        await seams.call_event(self, "on_client_disconnected", self._client)
        await seams.call_event(self, "on_participant_left", self._client, "left")

    async def fire_app_message(self, message: Any) -> None:
        await seams.call_event(self, "on_app_message", message, self._client)


class ScriptedTurnAnalyzer(BaseTurnAnalyzer):
    """Deterministic zero-thread ``BaseTurnAnalyzer`` for virtualized turn stop strategies."""

    def __init__(
        self,
        *,
        sample_rate: int | None = None,
        ledger: Ledger | None = None,
        early_eou: dict[int, int] | None = None,
        late_eou: dict[int, int] | None = None,
    ) -> None:
        super().__init__(sample_rate=sample_rate)
        self._turn_params = BaseTurnParams()
        self._triggered = False
        self._ledger = ledger
        self._early = dict(early_eou or {})
        self._late = dict(late_eou or {})
        self._turns = 0

    @property
    def speech_triggered(self) -> bool:
        return self._triggered

    @property
    def params(self) -> BaseTurnParams:
        return self._turn_params

    def append_audio(self, buffer: bytes, is_speech: bool) -> EndOfTurnState:
        if is_speech:
            self._triggered = True
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self) -> tuple[EndOfTurnState, Any]:
        self._turns += 1
        if self._turns in self._early:
            us = self._early[self._turns]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.early_eou", nth=self._turns, us=us
                )
            return EndOfTurnState.COMPLETE, None
        if self._turns in self._late:
            us = self._late[self._turns]
            if self._ledger is not None:
                self._ledger.append(
                    "world", "provider.fault_injected", of="turn.late_eou", nth=self._turns, us=us
                )
            if us > 0:
                await asyncio.sleep(to_seconds(us))
            return EndOfTurnState.COMPLETE, None
        return EndOfTurnState.COMPLETE, None

    def clear(self) -> None:
        self._triggered = False


class _PassThrough(FrameProcessor):
    """Replaces audio-only processors (such as ``VADProcessor``) without dropping frames."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def describe_service(service: object) -> str:
    """Short human-readable description of a substituted Pipecat service or analyzer."""
    cls_name = type(service).__name__
    model = seams.service_model(service)
    return f"{cls_name}({model})" if model else cls_name


def _walk_processors(root: FrameProcessor) -> Iterator[FrameProcessor]:
    for proc in root.processors:
        if isinstance(proc, (PipelineSource, PipelineSink)):
            continue
        yield proc
        yield from _walk_processors(proc)


def _holder(root: FrameProcessor, member: FrameProcessor) -> FrameProcessor | None:
    """The innermost processor around ``member`` that is not a plain ``Pipeline``."""
    for proc in root.processors:
        if proc is member:
            return None if type(root) is Pipeline else root
        if any(inner is member for inner in _walk_processors(proc)):
            inside = _holder(proc, member)
            return inside if inside is not None or type(root) is Pipeline else root
    return None


class _Substitution:
    """Stands Earful's parties in for the application's services in its pipeline. Each
    change either happens and is recorded for the header, or refuses the case."""

    def __init__(self, outer: Pipeline) -> None:
        self._outer = outer
        self.replaced: list[Replaced] = []
        self.carried: dict[str, Any] = {}

    def _refuse(self, member: FrameProcessor) -> CaseRefused:
        holder = _holder(self._outer, member)
        where = f"inside a {type(holder).__name__}" if holder is not None else "out of reach"
        return CaseRefused(
            f"{describe_service(member)} sits {where}: Earful stands in for a service only "
            "where a Pipeline lists it, so it would run in place of Earful's"
        )

    def replace(self, where: str, old: FrameProcessor, new: FrameProcessor) -> Replaced:
        if not seams.replace_in_pipeline(self._outer, old, new):
            raise self._refuse(old)
        return self.override(where, describe_service(old))

    def insert_after(self, anchor: FrameProcessor, new: FrameProcessor) -> None:
        if not seams.insert_after_in_pipeline(self._outer, anchor, new):
            raise self._refuse(anchor)

    def override(self, where: str, what: str) -> Replaced:
        done = Replaced(where, what)
        self.replaced.append(done)
        return done


def _unique_services(services: Iterator[Any]) -> list[Any]:
    seen_ids: set[int] = set()
    unique = []
    for service in services:
        if id(service) not in seen_ids:
            seen_ids.add(id(service))
            unique.append(service)
    return unique


def _stand_in_llm(subs: _Substitution, app_llm: LLMService, model: ScriptedLLM) -> None:
    """The scripted model takes the application's place, functions, handlers and settings."""
    seams.copy_llm_functions(app_llm, model)
    seams.copy_event_handlers(app_llm, model)
    subs.carried.update(seams.carry_llm_settings(app_llm, model))
    subs.replace("llm", app_llm, model)
    seams.forward_llm_methods(app_llm, model)


def _stand_in_tts(subs: _Substitution, app_tts: TTSService, voice: StampedTTS, asked: bool) -> None:
    """The scripted voice takes the application's place, and gives word times when the
    application's voice does. ``asked``: the case asks for word times whatever it does."""
    for text_type, transform in seams.tts_text_transforms(app_tts):
        voice.add_text_transformer(transform, text_type)
    seams.copy_event_handlers(app_tts, voice)
    subs.replace("tts", app_tts, voice)
    seams.forward_tts_methods(app_tts, voice)
    if seams.gives_word_times(app_tts):
        voice.give_word_times()
        subs.carried["tts.word_timestamps"] = True
    elif asked:
        subs.override("tts.word_timestamps", f"{describe_service(app_tts)} gives none")


@dataclass(frozen=True)
class VirtualizedPipeline:
    """The result of inspecting and virtualizing an entrypoint's ``PipelineWorker``."""

    user: LLMUserAggregator
    assistant: LLMAssistantAggregator
    context: LLMContext
    substituted: dict[str, str]
    carried: dict[str, Any]
    vad_start_secs: float
    vad_stop_secs: float
    session_override: dict[str, Any]
    options: dict[str, Any]
    realtime_service: Any = None


def virtualize_pipeline(
    worker: PipelineWorker,
    *,
    user_input: ScriptedUser,
    stt: ScriptedSTT,
    model: ScriptedLLM,
    voice: StampedTTS,
    output: ClockedOutput,
    default_vad_start: float,
    default_vad_stop: float,
    default_speech_timeout: float = 0.6,
    word_timestamps: bool = False,
    ledger: Ledger | None = None,
    early_eou: dict[int, int] | None = None,
    late_eou: dict[int, int] | None = None,
) -> VirtualizedPipeline:
    """Inspect ``worker``'s pipeline graph and substitute provider services in place."""
    outer = seams.worker_pipeline(worker)
    all_procs = list(_walk_processors(outer))

    realtime_procs = [p for p in all_procs if seams.is_realtime_llm(p)]
    realtime_service: Any = None
    if realtime_procs:
        if not seams.is_openai_realtime_llm(realtime_procs[0]):
            raise CaseRefused(
                f"{type(realtime_procs[0]).__name__} is an unsupported speech-to-speech model; "
                "Earful supports OpenAIRealtimeLLMService for realtime pipelines"
            )
        realtime_service = realtime_procs[0]

    if not any(p is user_input for p in all_procs):
        raise CaseRefused("entrypoint pipeline does not include transport.input()")
    if not any(p is output for p in all_procs):
        raise CaseRefused("entrypoint pipeline does not include transport.output()")

    users = [p for p in all_procs if isinstance(p, LLMUserAggregator)]
    assistants = [p for p in all_procs if isinstance(p, LLMAssistantAggregator)]
    if len(users) != 1 or len(assistants) != 1:
        raise CaseRefused(
            "entrypoint pipeline must include one LLMUserAggregator and one LLMAssistantAggregator"
        )
    user_agg, assistant_agg = users[0], assistants[0]
    context = user_agg.context
    if assistant_agg.context is not context:
        raise CaseRefused("entrypoint user and assistant aggregators must share one LLMContext")

    if seams.summaries_enabled(seams.aggregator_params(assistant_agg)):
        raise CaseRefused(
            "enable_auto_context_summarization summarizes the context with a model call of its "
            "own, which Earful does not script"
        )

    subs = _Substitution(outer)
    vad_procs = [p for p in all_procs if isinstance(p, VADProcessor)]

    if realtime_service is not None:
        subs.override("realtime_llm", describe_service(realtime_service))
        seams.zero_realtime_handoff_delay(user_agg)
        if not seams.realtime_turn_detection_disabled(realtime_service):
            user_input.disable_local_vad()
    else:
        # Replace STT, LLM, TTS, and any standalone VADProcessor in place.
        app_stts = [p for p in all_procs if isinstance(p, STTService) and p is not stt]
        app_llms = _unique_services(
            p for p in all_procs if isinstance(p, LLMService) and p is not model
        )
        app_ttss = _unique_services(
            p for p in all_procs if isinstance(p, TTSService) and p is not voice
        )
        if len(app_llms) > 1:
            raise CaseRefused(
                f"entrypoint pipeline contains a second LLMService ({type(app_llms[1]).__name__}); "
                "Earful scripts one LLMService per pipeline"
            )
        if len(app_ttss) > 1:
            raise CaseRefused(
                f"entrypoint pipeline contains a second TTSService ({type(app_ttss[1]).__name__}); "
                "Earful scripts one TTSService per pipeline"
            )

        if app_stts:
            for extra_stt in app_stts[1:]:
                subs.replace("stt", extra_stt, _PassThrough())
            seams.copy_event_handlers(app_stts[0], stt)
            subs.replace("stt", app_stts[0], stt)
        elif not any(p is stt for p in all_procs):
            subs.insert_after(user_input, stt)

        if app_llms:
            _stand_in_llm(subs, app_llms[0], model)
        elif not any(p is model for p in all_procs):
            raise CaseRefused("entrypoint pipeline does not include an LLMService")

        if app_ttss:
            _stand_in_tts(subs, app_ttss[0], voice, word_timestamps)
        elif not any(p is voice for p in all_procs):
            subs.insert_after(model, voice)

    # The VAD timing the application set, on a VADProcessor or on the user aggregator.
    vad_start, vad_stop = default_vad_start, default_vad_stop
    found: list[tuple[Any, Any, Any]] = []
    for vad_proc in vad_procs:
        subs.replace("vad", vad_proc, _PassThrough())
        found.append(seams.processor_vad(vad_proc))
    found.append(seams.virtualize_vad(user_agg))  # the aggregator's, if any, decides
    for vad_analyzer, found_start, found_stop in found:
        if vad_analyzer is None:
            continue
        subs.override("vad", describe_service(vad_analyzer))
        if isinstance(found_start, (int, float)):
            vad_start = float(found_start)
        if isinstance(found_stop, (int, float)):
            vad_stop = float(found_stop)
        user_input.set_vad_params(start_secs=vad_start, stop_secs=vad_stop)

    if completion := seams.virtualize_turn_completion(user_agg, default_speech_timeout):
        subs.override("turn_completion", completion)

    # Virtualize any TurnAnalyzerUserTurnStopStrategy (e.g. SmartTurn) on the user aggregator.
    for strategy in seams.turn_analyzer_strategies(user_agg):
        analyzer = ScriptedTurnAnalyzer(ledger=ledger, late_eou=late_eou)
        old_analyzer = seams.replace_turn_analyzer(strategy, analyzer)
        if not isinstance(old_analyzer, ScriptedTurnAnalyzer):
            subs.override("turn_analyzer", describe_service(old_analyzer))
        user_input.clear_late_eou()
    named = substituted(subs.replaced)

    # Read effective turn strategy and timing metadata for the run header.
    user_params = seams.aggregator_params(user_agg)
    strategies = seams.turn_controller(user_agg).user_turn_strategies
    start_names = [format_start_strategy(s) for s in (strategies.start or [])]
    stop_list = list(strategies.stop or [])
    stop_names = [type(s).__name__ for s in stop_list]

    if any(isinstance(s, TurnAnalyzerUserTurnStopStrategy) for s in stop_list):
        min_ep_us = 0
        turn_end_us = to_us(vad_stop)
        turn_det: str | None = named.get("turn_analyzer", "ScriptedTurnAnalyzer")
    elif stop_list and isinstance(stop_list[0], SpeechTimeoutUserTurnStopStrategy):
        speech_timeout = float(seams.speech_timeout(stop_list[0]))
        min_ep_us = to_us(speech_timeout)
        turn_end_us = to_us(vad_stop) + min_ep_us
        turn_det = None
    else:
        min_ep_us = 0
        turn_end_us = to_us(vad_stop)
        turn_det = named.get("turn_analyzer")

    session_override: dict[str, Any] = {
        "min_interruption_duration_us": to_us(vad_start),
        "min_endpointing_delay_us": min_ep_us,
        "max_endpointing_delay_us": to_us(user_params.user_turn_stop_timeout),
        "turn_end_delay_us": turn_end_us,
        "turn_detection": turn_det,
    }
    options: dict[str, Any] = {
        "user_turn_start": ", ".join(start_names),
        "user_turn_stop": ", ".join(stop_names),
        "pipeline": [
            pipeline_shape(p)
            for p in outer.processors
            if not isinstance(p, (PipelineSource, PipelineSink))
        ],
    }

    return VirtualizedPipeline(
        user=user_agg,
        assistant=assistant_agg,
        context=context,
        substituted=named,
        carried=subs.carried,
        vad_start_secs=vad_start,
        vad_stop_secs=vad_stop,
        session_override=session_override,
        options=options,
        realtime_service=realtime_service,
    )


__all__ = [
    "VIRTUAL_ENV_DEFAULTS",
    "FakeRunnerArguments",
    "ScriptedTurnAnalyzer",
    "VirtualClient",
    "VirtualEnv",
    "VirtualTransport",
    "VirtualizedPipeline",
    "describe_service",
    "virtualize_pipeline",
]
