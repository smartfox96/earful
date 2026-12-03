"""Reference cases: one per behaviour the recorded ledgers and historical checks rest on."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import livekit.agents as lk

from ..core.backend import effect
from ..scripted.reference_cases import BOOKING_ACK, BOOKING_INTENT, LONG_REPLY, REFERENCES
from . import seams
from .harness import Case
from .providers import Reply, UserSpeech

__all__ = [
    "BOOKING_ACK",
    "BOOKING_INTENT",
    "CASES",
    "LONG_REPLY",
    "BookingAgent",
    "Reservations",
    "barge_in_mid_word",
    "book_then_interrupt",
    "greeting",
    "hangs_up",
    "realtime_book_then_interrupt",
    "reserve_table",
    "speak_over_new_turn",
]


def _last_user_text(items: list[dict[str, Any]]) -> str:
    for item in reversed(items):
        if item["type"] == "message" and item.get("role") == "user":
            return item.get("text") or ""
    return ""


_barge_in_policy = REFERENCES["barge_in_mid_word"].policy


class Reservations:
    """Stands in for the reservation service: a booking is one backend write."""

    async def create(self, party_size: int) -> str:
        return await effect(BOOKING_INTENT, {"party_size": party_size})


class BookingAgent(lk.Agent):
    """An agent as an application writes one: it knows nothing of Earful."""

    def __init__(self, reservations: Reservations) -> None:
        super().__init__(instructions="You take restaurant reservations.")
        self._reservations = reservations

    @lk.function_tool
    async def create_reservation(self, party_size: int) -> str:
        """Create a reservation.

        Args:
            party_size: Number of guests
        """
        receipt = await self._reservations.create(party_size)
        return f"Reservation {receipt} confirmed for {party_size} guests."


def _restaurant_host() -> lk.Agent:
    return lk.Agent(instructions="You are a restaurant host.")


def _booking_agent() -> BookingAgent:
    return BookingAgent(Reservations())


def _reference(name: str) -> Case:
    spec = REFERENCES[name]
    return Case(
        name=name,
        agent=_booking_agent if spec.uses_tool else _restaurant_host,
        speeches=list(spec.speeches),
        policy=spec.policy,
        intents=list(spec.intents),
        hangup=spec.hangup,
        drain_delay=spec.drain_delay,
    )


def greeting() -> Case:
    return _reference("greeting")


def reserve_table() -> Case:
    return _reference("reserve_table")


def barge_in_mid_word() -> Case:
    """One user turn, a long reply, and an interruption that lands inside a word."""
    return _reference("barge_in_mid_word")


def hangs_up() -> Case:
    return _reference("hangs_up")


def book_then_interrupt() -> Case:
    """livekit/agents#3702: the user interrupts while the agent acknowledges a booking."""
    return _reference("book_then_interrupt")


class _BookingRealtimeModel(lk.llm.RealtimeModel):
    def __init__(self) -> None:
        super().__init__(
            capabilities=seams.realtime_capabilities(
                message_truncation=True,
                turn_detection=True,
                user_transcription=True,
                auto_tool_reply_generation=False,
                audio_output=True,
                manual_function_calls=False,
            )
        )

    @property
    def model(self) -> str:
        return "gpt-realtime"

    def session(self, **kwargs: Any) -> Any:
        raise AssertionError("the realtime session must be substituted")

    async def aclose(self) -> None:
        pass


def realtime_book_then_interrupt() -> Case:
    """An interrupted realtime reply carries a completed booking's tool result."""

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[Any] = lk.AgentSession(llm=_BookingRealtimeModel())
        await session.start(_booking_agent(), room=ctx.room)

    return replace(
        book_then_interrupt(),
        name="realtime_book_then_interrupt",
        agent=None,
        entrypoint=entrypoint,
    )


def _slow_menu_policy(items: list[dict[str, Any]]) -> Reply:
    text = _last_user_text(items).lower()
    if "dessert" in text:
        return Reply(text="For dessert we have a dark chocolate tart.")
    if "menu" in text:
        return Reply(text=LONG_REPLY, ttft=0.3, duration=0.6)
    return Reply(text="Sorry, could you repeat that?")


def speak_over_new_turn() -> Case:
    """livekit/agents#5509: a reply still being generated starts playing over a new user turn."""
    return Case(
        name="speak_over_new_turn",
        agent=lambda: lk.Agent(instructions="You are a restaurant host."),
        speeches=[
            UserSpeech(start=0.5, end=2.5, transcript="Tell me about the menu."),
            UserSpeech(start=3.2, end=4.6, transcript="Actually what about dessert?"),
        ],
        policy=_slow_menu_policy,
        # Puts the first audio after the new turn's VAD start and before its first interim.
        tts_ttfb=0.35,
    )


CASES = {
    "greeting": greeting,
    "reserve_table": reserve_table,
    "barge_in_mid_word": barge_in_mid_word,
    "hangs_up": hangs_up,
    "book_then_interrupt": book_then_interrupt,
    "speak_over_new_turn": speak_over_new_turn,
}
