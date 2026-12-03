"""A host prewarms its worker, answers room RPCs and publishes background audio."""

import asyncio
import datetime
from typing import Any

import livekit.agents as lk
from pydantic import BaseModel

from earful.livekit import Case, ScriptedModel, UserSpeech
from shapes.corpus import judged


def prewarm(proc: Any) -> None:
    assert proc.executor_type is lk.JobExecutorType.PROCESS
    proc.userdata["host"] = "Mira"


async def entrypoint(ctx: Any) -> None:
    class Arrival(BaseModel):
        at: datetime.datetime

    assert ctx.is_fake_job()
    at = await asyncio.to_thread(datetime.datetime.now, datetime.timezone.utc)
    assert Arrival(at=at).at.date() == datetime.date.today()
    await ctx.connect()
    participant = ctx.room.local_participant

    @participant.register_rpc_method("greet")
    def greet(data: Any) -> str:
        return f"{ctx.proc.userdata['host']} welcomes {data.payload}"

    assert await participant.invoke_rpc("greet", "Sam") == "Mira welcomes Sam"
    session: lk.AgentSession[Any] = lk.AgentSession()
    await session.start(agent=lk.Agent(instructions="Greet the guest."), room=ctx.room)
    player = lk.BackgroundAudioPlayer()
    await player.start(room=ctx.room, agent_session=session)
    await player.aclose()


def case() -> Case:
    return Case(
        name="background_audio_and_prewarm",
        prewarm=prewarm,
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Hello.")],
        policy=ScriptedModel().otherwise(say="Welcome to the restaurant."),
    )


SHOULD = judged(M1="pass", M2="pass", L1="pass")
NOT_VARIED = {
    "a starting history": "the entrypoint creates its own session",
    "a reply voiced in two parts": "the entrypoint owns the voice hook",
}
