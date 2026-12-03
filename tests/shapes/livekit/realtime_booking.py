"""A booking agent runs through the SDK's realtime model interface in a room."""

from dataclasses import replace
from typing import Any

import livekit.agents as lk
from livekit.agents.llm import RealtimeModel

from earful.livekit import Case, seams
from earful.livekit.cases import BookingAgent, Reservations, reserve_table
from shapes.corpus import judged


class BookingModel(RealtimeModel):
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
        raise AssertionError("the realtime provider must be substituted")

    async def aclose(self) -> None:
        pass


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    session: lk.AgentSession[Any] = lk.AgentSession(llm=BookingModel())
    await session.start(BookingAgent(Reservations()), room=ctx.room)


def case() -> Case:
    return replace(reserve_table(), name="realtime_booking", agent=None, entrypoint=entrypoint)


SHOULD = judged(A2="pass", A3="pass", M1="pass", M2="pass", L1="pass")
NOT_VARIED = {
    "a starting history": "the entrypoint owns its context",
    "a reply voiced in two parts": "the realtime entrypoint owns its agent and voice",
}
