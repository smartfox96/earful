"""In-memory Pipecat execution container and in-place pipeline service virtualization."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from pipecat.pipeline.pipeline import Pipeline, PipelineSink, PipelineSource
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMAssistantAggregator,
    LLMUserAggregator,
)
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.llm_service import LLMService
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)

from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..core.timebase import to_us
from ..scripted.env import VIRTUAL_ENV_DEFAULTS, VirtualEnv
from ..scripted.settings import Replaced, substituted
from . import seams
from .pipeline import format_start_strategy, pipeline_shape
from .providers import ScriptedLLM, ScriptedSTT, ScriptedUser, StampedTTS
from .sink import ClockedOutput
from .transport import (
    FakeRunnerArguments,
    ScriptedTurnAnalyzer,
    VirtualClient,
    VirtualTransport,
    _PassThrough,
    describe_service,
)

_REFUSED_START_STRATEGIES = frozenset({"ExternalUserTurnStartStrategy"})
_REFUSED_STOP_STRATEGIES = frozenset(
    {
        "ExternalUserTurnStopStrategy",
        "EagerUserTurnStopStrategy",
        "ClassifierUserTurnStopStrategy",
    }
)


def _walk_processors(root: FrameProcessor) -> Iterator[FrameProcessor]:
    for proc in root.processors:
        if not isinstance(proc, (PipelineSource, PipelineSink)):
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
    """Replace application services and record each substitution in the header."""

    def __init__(self, outer: Pipeline) -> None:
        self._outer = outer
        self.replaced: list[Replaced] = []
        self.carried: dict[str, Any] = {}

    def refuse(self, member: FrameProcessor) -> CaseRefused:
        holder = _holder(self._outer, member)
        where = f"inside a {type(holder).__name__}" if holder is not None else "out of reach"
        return CaseRefused(
            f"{describe_service(member)} sits {where}: Earful stands in for a service only "
            "where a Pipeline lists it, so it would run in place of Earful's"
        )

    def replace(self, where: str, old: FrameProcessor, new: FrameProcessor) -> None:
        if not seams.replace_in_pipeline(self._outer, old, new):
            raise self.refuse(old)
        self.override(where, describe_service(old))

    def insert_after(self, anchor: FrameProcessor, new: FrameProcessor) -> None:
        if not seams.insert_after_in_pipeline(self._outer, anchor, new):
            raise self.refuse(anchor)

    def override(self, where: str, what: str) -> None:
        self.replaced.append(Replaced(where, what))


def _unique_services(services: Iterator[Any]) -> list[Any]:
    return list({id(service): service for service in services}.values())


def _refuse_foreign_extensions(service: Any) -> None:
    foreign = [name for name in seams.extensions(service) if name != "AsyncToolLLMExtension"]
    if foreign:
        raise CaseRefused(
            f"entrypoint attaches the LLM extension {foreign[0]}, which can change what the "
            "model's replies say on their way out; Earful scripts the model"
        )


def _stand_in_llm(
    subs: _Substitution,
    app_llm: LLMService,
    model: ScriptedLLM,
    registrations: seams.Registrations,
    context: LLMContext,
) -> None:
    _refuse_foreign_extensions(app_llm)
    registrations.copy(app_llm, model, context.tools)
    seams.copy_event_handlers(app_llm, model)
    subs.carried.update(seams.carry_llm_settings(app_llm, model))
    subs.replace("llm", app_llm, model)
    seams.forward_llm_methods(app_llm, model)


def _stand_in_tts(
    subs: _Substitution, app_tts: TTSService, voice: StampedTTS, asked: bool | None
) -> None:
    for text_type, transform in seams.tts_text_transforms(app_tts):
        voice.add_text_transformer(transform, text_type)
    seams.copy_event_handlers(app_tts, voice)
    subs.replace("tts", app_tts, voice)
    seams.forward_tts_methods(app_tts, voice)
    app_gives = seams.gives_word_times(app_tts)
    if app_gives and asked is not False:
        voice.give_word_times()
        subs.carried["tts.word_timestamps"] = True
    elif asked is not None and asked != app_gives:
        gives = "word times" if app_gives else "none"
        subs.override("tts.word_timestamps", f"{describe_service(app_tts)} gives {gives}")


def _refuse_unsupported_strategies(user_agg: LLMUserAggregator) -> None:
    strategies = seams.turn_controller(user_agg).user_turn_strategies
    if type(strategies).__name__ == "ExternalUserTurnStrategies":
        raise CaseRefused(
            "ExternalUserTurnStrategies delegates turn boundaries outside the pipeline, "
            "which Earful does not model"
        )
    for strat in strategies.start or ():
        name = type(strat).__name__
        if name in _REFUSED_START_STRATEGIES:
            raise CaseRefused(f"{name} is not supported in Earful entrypoint runs")
    for strat in strategies.stop or ():
        name = type(strat).__name__
        if name in _REFUSED_STOP_STRATEGIES:
            raise CaseRefused(f"{name} is not supported in Earful entrypoint runs")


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
    has_downstream_tts: bool = False


def virtualize_pipeline(
    worker: PipelineWorker,
    *,
    registrations: seams.Registrations,
    user_input: ScriptedUser,
    stt: ScriptedSTT,
    model: ScriptedLLM,
    voice: StampedTTS,
    output: ClockedOutput,
    default_vad_start: float,
    default_vad_stop: float,
    default_speech_timeout: float = 0.6,
    override_stop_timeout: float | None = None,
    transport_vad: tuple[Any | None, float | None, float | None, Any | None] | None = None,
    word_timestamps: bool | None = None,
    ledger: Ledger | None = None,
    late_eou: dict[int, int] | None = None,
) -> VirtualizedPipeline:
    outer = seams.worker_pipeline(worker)
    all_procs = list(_walk_processors(outer))

    realtime_procs = _unique_services(p for p in all_procs if seams.is_realtime_llm(p))
    realtime_service: Any = None
    if realtime_procs:
        if len(realtime_procs) > 1:
            raise CaseRefused(
                "entrypoint pipeline contains a second realtime LLM "
                f"({type(realtime_procs[1]).__name__}); Earful scripts one per pipeline"
            )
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
    has_downstream_tts = False

    if realtime_service is not None:
        if _holder(outer, realtime_service) is not None:
            raise subs.refuse(realtime_service)
        _refuse_foreign_extensions(realtime_service)
        other_llms = _unique_services(
            p
            for p in all_procs
            if isinstance(p, LLMService) and p is not realtime_service and p is not model
        )
        if other_llms:
            raise CaseRefused(
                f"entrypoint pipeline combines {type(realtime_service).__name__} with a second "
                f"LLMService ({type(other_llms[0]).__name__}); Earful scripts one LLM per pipeline"
            )
        other_stts = [p for p in all_procs if isinstance(p, STTService) and p is not stt]
        if other_stts:
            raise CaseRefused(
                f"entrypoint pipeline combines {type(realtime_service).__name__} with STTService "
                f"({type(other_stts[0]).__name__}); Earful models realtime input on the realtime "
                "service directly"
            )
        app_ttss = _unique_services(
            p for p in all_procs if isinstance(p, TTSService) and p is not voice
        )
        if len(app_ttss) > 1:
            raise CaseRefused(
                f"entrypoint pipeline contains a second TTSService ({type(app_ttss[1]).__name__}); "
                "Earful scripts one TTSService per pipeline"
            )
        if app_ttss:
            if not seams.realtime_outputs_text_only(realtime_service):
                raise CaseRefused(
                    f"entrypoint pipeline combines audio-modality "
                    f"{type(realtime_service).__name__} with TTSService "
                    f"({type(app_ttss[0]).__name__}); set output_modalities=['text'] to pair "
                    "realtime text output with a downstream voice"
                )
            _stand_in_tts(subs, app_ttss[0], voice, word_timestamps)
            has_downstream_tts = True
        subs.override("realtime_llm", describe_service(realtime_service))
        seams.zero_realtime_handoff_delay(user_agg)
        if not seams.realtime_turn_detection_disabled(realtime_service):
            user_input.disable_local_vad()
    else:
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
            _stand_in_llm(subs, app_llms[0], model, registrations, context)
        elif not any(p is model for p in all_procs):
            raise CaseRefused("entrypoint pipeline does not include an LLMService")

        if app_ttss:
            _stand_in_tts(subs, app_ttss[0], voice, word_timestamps)
        else:
            if word_timestamps is None:
                voice.give_word_times()
            if voice not in all_procs:
                subs.insert_after(model, voice)

    vad_start, vad_stop = default_vad_start, default_vad_stop
    found: list[tuple[Any, Any, Any]] = []
    if transport_vad is not None and transport_vad[0] is not None:
        found.append((transport_vad[0], transport_vad[1], transport_vad[2]))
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
    _refuse_unsupported_strategies(user_agg)

    if override_stop_timeout is not None:
        seams.set_stop_timeout(user_agg, override_stop_timeout)

    for strategy in seams.turn_analyzer_strategies(user_agg):
        analyzer = ScriptedTurnAnalyzer(ledger=ledger, late_eou=late_eou)
        old_analyzer = seams.replace_turn_analyzer(strategy, analyzer)
        if not isinstance(old_analyzer, ScriptedTurnAnalyzer):
            subs.override("turn_analyzer", describe_service(old_analyzer))
        user_input.clear_late_eou()
    named = substituted(subs.replaced)

    user_params = seams.aggregator_params(user_agg)
    strategies = seams.turn_controller(user_agg).user_turn_strategies
    start_names = [format_start_strategy(s) for s in (strategies.start or [])]
    stop_list = list(strategies.stop or [])
    stop_names = [type(s).__name__ for s in stop_list]
    speech_strat = next(
        (s for s in stop_list if isinstance(s, SpeechTimeoutUserTurnStopStrategy)), None
    )

    if any(isinstance(s, TurnAnalyzerUserTurnStopStrategy) for s in stop_list):
        if speech_strat is not None and seams.stop_mode(user_agg) == "all":
            min_ep_us = to_us(float(seams.speech_timeout(speech_strat)))
            turn_end_us = to_us(vad_stop) + min_ep_us
        else:
            min_ep_us = 0
            turn_end_us = to_us(vad_stop)
        turn_det: str | None = named.get("turn_analyzer", "ScriptedTurnAnalyzer")
    elif speech_strat is not None:
        speech_timeout = float(seams.speech_timeout(speech_strat))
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
        has_downstream_tts=has_downstream_tts,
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
