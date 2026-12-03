"""An application starts a room session with its own cascade provider configuration."""

from typing import Any

import livekit.agents as lk

from earful.livekit import Case, ScriptedModel, UserSpeech
from shapes.corpus import judged


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    session: lk.AgentSession[Any] = lk.AgentSession(
        stt="deepgram/nova-3", llm="openai/gpt-4o-mini", tts="cartesia/sonic-2"
    )
    await session.start(agent=lk.Agent(instructions="You are a host."), room=ctx.room)


def case() -> Case:
    return Case(
        name="entrypoint_agent",
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Hello.")],
        policy=ScriptedModel().otherwise(say="Welcome to the restaurant."),
    )


SHOULD = judged(M1="pass", M2="pass", L1="pass")
NOT_VARIED = {
    "a starting history": "the entrypoint owns its context",
    "a reply voiced in two parts": "the entrypoint owns its agent and voice hook",
}
