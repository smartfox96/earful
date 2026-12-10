"""Reference cases: one per behaviour the recorded Pipecat ledgers rest on."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import Frame, LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.llm_service import FunctionCallParams, LLMService
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.base_transport import BaseTransport
from pipecat.turns.user_start.transcription_user_turn_start_strategy import (
    TranscriptionUserTurnStartStrategy,
)
from pipecat.turns.user_start.vad_user_turn_start_strategy import VADUserTurnStartStrategy
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from ..core.backend import effect
from ..core.context_policy import ContextPolicy
from ..scripted.case import Delay, Fault, Intent
from ..scripted.http import HttpRoute
from ..scripted.playbook import ScriptedModel, tool_succeeded, user_said
from ..scripted.reference_cases import BOOKING_CALL, BOOKING_INTENT, REFERENCES
from ..scripted.world import UserSpeech
from .harness import Case
from .pipeline import Ends

MENU = (
    "Tonight we have a roasted squash soup to start. Then grilled sea bass with lemon "
    "butter, or a slow braised short rib. For dessert there is a dark chocolate tart."
)  # 29 words, 124 letters -> 7.44 s of audio at 0.06 s per letter


def _no_functions(llm: LLMService) -> LLMContext:
    return LLMContext()


RESERVATION_INTENT = "reserve-table-1"


def _offer_reservations(
    llm: LLMService[Any], *, intent: str, cancel_on_interruption: bool
) -> LLMContext:
    async def create_reservation(params: FunctionCallParams) -> None:
        receipt = await effect(intent, dict(params.arguments))
        await params.result_callback(
            f"Reservation {receipt} confirmed for {params.arguments['party_size']} guests."
        )

    llm.register_function(
        "create_reservation", create_reservation, cancel_on_interruption=cancel_on_interruption
    )
    return LLMContext(
        tools=ToolsSchema(
            standard_tools=[
                FunctionSchema(
                    name="create_reservation",
                    description="Book a table for the party.",
                    properties={"party_size": {"type": "integer"}},
                    required=["party_size"],
                )
            ]
        )
    )


def _takes_reservations(llm: LLMService) -> LLMContext:
    return _offer_reservations(llm, intent=BOOKING_INTENT, cancel_on_interruption=True)


def cough_during_tool_call(*, cancel_on_interruption: bool = True) -> Case:
    """A reservation commits while an empty speech turn interrupts the tool call."""

    def offer_reservations(llm: LLMService) -> LLMContext:
        return _offer_reservations(
            llm, intent=RESERVATION_INTENT, cancel_on_interruption=cancel_on_interruption
        )

    return Case(
        name="cough_during_tool_call",
        bot=offer_reservations,
        speeches=[
            UserSpeech(start=0.5, end=2.5, transcript="A table for six tonight, please."),
            UserSpeech(start=4.0, end=4.4, transcript="", expects_reply=False),
        ],
        policy=ScriptedModel()
        .when(tool_succeeded(), say="Your table is booked.", claims=[RESERVATION_INTENT])
        .otherwise(say="", call=("create_reservation", {"party_size": 6})),
        intents=[Intent(RESERVATION_INTENT, tools=("create_reservation",))],
        delays=[Delay("backend.latency", 1, 3.0)],
        tts_word_timestamps=False,
    )


def _reference(name: str) -> Case:
    spec = REFERENCES[name]
    return Case(
        name=name,
        bot=_takes_reservations if spec.uses_tool else _no_functions,
        speeches=list(spec.speeches),
        policy=spec.policy,
        intents=list(spec.intents),
        hangup=spec.hangup,
        drain_delay=spec.drain_delay,
        tts_word_timestamps=spec.word_timestamps,
    )


def greeting() -> Case:
    """One user turn, and a reply of two sentences that plays to its end."""
    return _reference("greeting")


def reserve_table() -> Case:
    """A function call that makes one backend write, and the reply that confirms it."""
    return _reference("reserve_table")


def barge_in_mid_word() -> Case:
    """A long reply, and a user who speaks over it inside a word."""
    return _reference("barge_in_mid_word")


def book_then_interrupt() -> Case:
    return _reference("book_then_interrupt")


def realtime_book_then_interrupt() -> Case:
    """Judge the interrupted booking with Pipecat's OpenAI Realtime service."""
    from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService

    async def run_bot(transport: Any) -> None:
        llm = OpenAIRealtimeLLMService(api_key=os.environ["OPENAI_API_KEY"])
        context = _offer_reservations(llm, intent=BOOKING_INTENT, cancel_on_interruption=True)
        pair = LLMContextAggregatorPair(context)
        pipeline = Pipeline(
            [transport.input(), pair.user(), llm, transport.output(), pair.assistant()]
        )
        await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipeline))

    return replace(
        book_then_interrupt(),
        name="realtime_book_then_interrupt",
        bot=None,
        entrypoint=run_bot,
        context_policy=ContextPolicy(allow_synthetic_turns=True),
    )


class _PassesOn(FrameProcessor):
    """A processor of the application between the model and the voice: it passes every frame."""

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def _own_pipeline(ends: Ends) -> list[FrameProcessor]:
    turns = UserTurnStrategies(
        start=[VADUserTurnStartStrategy(), TranscriptionUserTurnStartStrategy()],
        stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=0.8)],
    )
    params = LLMUserAggregatorParams(user_turn_strategies=turns, empty_user_turn=None)
    pair = LLMContextAggregatorPair(ends.context, user_params=params)
    processors = [ends.input, ends.stt, pair.user(), ends.llm, _PassesOn(), ends.tts]
    return [*processors, ends.output, pair.assistant()]


def own_pipeline() -> Case:
    """A pipeline of the application's own, with a second turn start strategy and a processor
    between the model and the voice: the header names both."""
    return Case(
        name="own_pipeline",
        bot=_no_functions,
        speeches=[UserSpeech(start=0.5, end=1.0, transcript="Hello.")],
        policy=ScriptedModel().otherwise(say="Good morning. How can I help you today?"),
        pipeline=_own_pipeline,
        user_speech_timeout=0.8,
    )


def hangs_up() -> Case:
    """The user hangs up while the booking is confirmed."""
    return _reference("hangs_up")


def speak_over_new_turn() -> Case:
    """A delayed first reply competes with a new user turn about dessert."""
    return Case(
        "speak_over_new_turn",
        _no_functions,
        [
            UserSpeech(0.5, 2.5, "Tell me about the menu."),
            UserSpeech(3.85, 4.6, "Actually what about dessert?"),
        ],
        ScriptedModel()
        .when(user_said("dessert"), say="We serve a chocolate tart.")
        .otherwise(say=MENU, ttft=0.3, duration=0.6),
        tts_ttfb=0.35,
    )


def entrypoint_greeting() -> Case:
    """The connection handler starts a greeting, then the user takes a turn."""
    from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
    from pipecat.audio.vad.silero import SileroVADAnalyzer
    from pipecat.processors.audio.vad_processor import VADProcessor
    from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
        TurnAnalyzerUserTurnStopStrategy,
    )

    async def run_bot(transport: BaseTransport) -> None:
        vad = VADProcessor(vad_analyzer=SileroVADAnalyzer())
        turns = UserTurnStrategies(
            stop=[TurnAnalyzerUserTurnStopStrategy(turn_analyzer=LocalSmartTurnAnalyzerV3())],
        )
        pair = LLMContextAggregatorPair(
            LLMContext(),
            user_params=LLMUserAggregatorParams(user_turn_strategies=turns),
        )
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        worker = PipelineWorker(
            Pipeline(
                [transport.input(), vad, pair.user(), llm, transport.output(), pair.assistant()]
            )
        )

        async def connected(_transport: BaseTransport, _client: Any) -> None:
            await worker.queue_frame(LLMRunFrame())

        transport.add_event_handler("on_client_connected", connected)
        await WorkerRunner(handle_sigint=False).run(worker)

    return Case(
        "entrypoint_greeting",
        entrypoint=run_bot,
        speeches=[UserSpeech(2.5, 3.2, "Are you open?")],
        policy=ScriptedModel()
        .when(user_said("open"), say="Yes, until nine.")
        .otherwise(say="Welcome to the restaurant."),
    )


def http_keyed_retry() -> Case:
    """The HTTP client repeats a committed booking after a lost connection with the same key."""
    import aiohttp

    url = "https://api.example/bookings"

    async def book(params: FunctionCallParams) -> None:
        async with aiohttp.ClientSession() as client:
            for _ in range(2):
                try:
                    async with client.post(
                        url,
                        json={"party": 4},
                        headers={
                            "Idempotency-Key": "reservation-for-four",
                        },
                    ) as response:
                        response.raise_for_status()
                        await params.result_callback((await response.json())["receipt"])
                        return
                except aiohttp.ServerDisconnectedError:
                    continue
        await params.result_callback("The booking service timed out.")

    async def run_bot(transport: BaseTransport) -> None:
        llm = OpenAILLMService(api_key=os.environ["OPENAI_API_KEY"])
        llm.register_function("book", book)
        pair = LLMContextAggregatorPair(LLMContext())
        pipe = Pipeline([transport.input(), pair.user(), llm, transport.output(), pair.assistant()])
        await WorkerRunner(handle_sigint=False).run(PipelineWorker(pipe))

    return Case(
        "http_keyed_retry",
        entrypoint=run_bot,
        speeches=[UserSpeech(0.5, 1.5, "Book a table for four.")],
        policy=ScriptedModel()
        .when(tool_succeeded("book"), say="Your table is booked.")
        .otherwise(call="book"),
        http=[HttpRoute("POST", url, intent=BOOKING_INTENT, tools=("book",))],
        backend_mode="keyed",
        faults=[Fault("http.connection_reset", 1, 0.4)],
        delays=[Delay("backend.latency", 2, 0.2)],
    )


def async_tool_interrupted() -> Case:
    """An async tool survives a new user turn and reports its result afterward."""
    case = cough_during_tool_call(cancel_on_interruption=False)
    return replace(
        case,
        name="async_tool_interrupted",
        tts_word_timestamps=None,
        speeches=[case.speeches[0], UserSpeech(4.0, 4.4, "Any news?")],
        policy=ScriptedModel()
        .when(tool_succeeded(), say="Your table is booked.", claims=[RESERVATION_INTENT])
        .when(user_said("news"), say="The restaurant is checking.")
        .when(user_said("table"), call=BOOKING_CALL)
        .otherwise(say="One moment."),
    )


def cut_without_word_times() -> Case:
    """A sentence-only voice is cut during its first sentence."""
    return replace(hangs_up(), name="cut_without_word_times", hangup=6.1, tts_word_timestamps=False)


def retires_intent() -> Case:
    """A caller withdraws a booking request and the bot makes no more writes."""
    case = reserve_table()
    return replace(
        case,
        name="retires_intent",
        speeches=[
            *case.speeches,
            UserSpeech(5.0, 6.0, "Actually cancel that.", retires=(BOOKING_INTENT,)),
        ],
        policy=ScriptedModel()
        .when(user_said("cancel"), say="Okay, I will stop.")
        .when(
            tool_succeeded(), say="Your table for six tonight is booked.", claims=[BOOKING_INTENT]
        )
        .otherwise(call=BOOKING_CALL),
    )


CASES = {
    "greeting": greeting,
    "reserve_table": reserve_table,
    "barge_in_mid_word": barge_in_mid_word,
    "hangs_up": hangs_up,
    "book_then_interrupt": book_then_interrupt,
    "own_pipeline": own_pipeline,
    "cough_during_tool_call": cough_during_tool_call,
    "realtime_book_then_interrupt": realtime_book_then_interrupt,
    "speak_over_new_turn": speak_over_new_turn,
    "entrypoint_greeting": entrypoint_greeting,
    "http_keyed_retry": http_keyed_retry,
    "async_tool_interrupted": async_tool_interrupted,
    "cut_without_word_times": cut_without_word_times,
    "retires_intent": retires_intent,
}
