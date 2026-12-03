"""A restaurant agent supplies its realtime model when it joins a room session."""

from dataclasses import replace
from typing import Any

import livekit.agents as lk
from livekit.agents.llm import RealtimeModel

from earful.livekit import Case
from earful.livekit.cases import BookingAgent, Reservations, reserve_table
from shapes.corpus import judged
from shapes.livekit.realtime_booking import BookingModel


class BookingAgentWithRealtimeModel(lk.Agent):
    def __init__(self) -> None:
        booking = BookingAgent(Reservations())
        super().__init__(instructions=booking.instructions, tools=booking.tools, llm=BookingModel())


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    session: lk.AgentSession[Any] = lk.AgentSession()
    await session.start(agent=BookingAgentWithRealtimeModel(), room=ctx.room)
    assert isinstance(session.llm, RealtimeModel)
    assert session.options.turn_handling["turn_detection"] == "realtime_llm"


def case() -> Case:
    return replace(reserve_table(), name="agent_owned_realtime", agent=None, entrypoint=entrypoint)


SHOULD = judged(A2="pass", A3="pass", M1="pass", M2="pass", L1="pass")
NOT_VARIED = {
    "a starting history": "the entrypoint owns its context",
    "a reply voiced in two parts": "the agent supplies its realtime voice",
}
