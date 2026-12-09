"""LiveKit applications of each entrypoint shape, their objects built at import. An agent
is built for each session, as LiveKit keeps a session's history on its agent."""

from __future__ import annotations

import logging
from typing import Any

import livekit.agents as lk

from earful.livekit import Case, ScriptedModel, Turn, UserSpeech, tool_returned, user_said
from earful.livekit.cases import _BookingRealtimeModel


@lk.function_tool
async def hours() -> str:
    """When the restaurant opens."""
    return "We open at five."


@lk.function_tool
async def menu() -> str:
    """Tonight's menu."""
    return "Squash soup."


class Host(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="You answer questions about the restaurant.", tools=[hours])


SESSION_TOOLS: list[Any] = [menu]
TURN_HANDLING: Any = {"interruption": {"min_duration": 0.5}}
REALTIME_TURN_HANDLING: Any = {"interruption": {"min_duration": 0.5}}
REALTIME_MODEL = _BookingRealtimeModel()

POLICY = (
    ScriptedModel()
    .when(tool_returned(), say="We open at five.")
    .when(user_said("open"), say="One moment.", call=("hours", {}))
    .otherwise(say="Hello.")
)
SPEECHES: list[UserSpeech | Turn] = [
    UserSpeech(0.5, 1.5, "When do you open?"),
    UserSpeech(5.0, 6.0, "Thank you."),
]


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    session: lk.AgentSession[Any] = lk.AgentSession(
        llm="openai/gpt-4o-mini", tools=SESSION_TOOLS, turn_handling=TURN_HANDLING
    )
    await session.start(agent=Host(), room=ctx.room)


async def realtime_entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    session: lk.AgentSession[Any] = lk.AgentSession(
        llm=REALTIME_MODEL, turn_handling=REALTIME_TURN_HANDLING
    )
    await session.start(agent=Host(), room=ctx.room)


CASES = {
    "agent": Case(
        name="twice_agent",
        agent=Host,
        speeches=SPEECHES,
        policy=POLICY,
        session_kwargs={"tools": SESSION_TOOLS},
    ),
    "entrypoint": Case(name="twice_entry", entrypoint=entrypoint, speeches=SPEECHES, policy=POLICY),
    "realtime": Case(
        name="twice_realtime", entrypoint=realtime_entrypoint, speeches=SPEECHES, policy=POLICY
    ),
}

# Everything an application could hold across runs, and the process state it configures.
OBJECTS: dict[str, object] = {
    "hours": hours,
    "menu": menu,
    "SESSION_TOOLS": SESSION_TOOLS,
    "TURN_HANDLING": TURN_HANDLING,
    "TURN_HANDLING.interruption": TURN_HANDLING["interruption"],
    "REALTIME_TURN_HANDLING": REALTIME_TURN_HANDLING,
    "Host": Host,
    "REALTIME_MODEL": REALTIME_MODEL,
    "AgentSession": lk.AgentSession,
    "logger livekit": logging.getLogger("livekit"),
    "logger livekit.agents": logging.getLogger("livekit.agents"),
}
