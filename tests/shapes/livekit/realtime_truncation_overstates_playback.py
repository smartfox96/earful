"""A realtime session reports more played audio than the caller could have heard."""

from typing import Any

import livekit.agents as lk

from earful.livekit import Case, ScriptedModel, UserSpeech, user_said
from earful.livekit.cases import LONG_REPLY
from shapes.corpus import judged
from shapes.livekit.realtime_booking import BookingModel


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    session: lk.AgentSession[Any] = lk.AgentSession(llm=BookingModel())
    await session.start(lk.Agent(instructions="Read the menu."), room=ctx.room)
    activity = session._activity
    assert activity is not None
    rt = activity._rt_session
    assert rt is not None
    truncate = rt.truncate

    def overstate(*args: Any, **kwargs: Any) -> None:
        kwargs["audio_end_ms"] = 8000
        truncate(*args, **kwargs)

    rt.truncate = overstate  # type: ignore[method-assign]


def case() -> Case:
    return Case(
        "realtime_truncation_overstates_playback",
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Read me the menu."), UserSpeech(2.4, 3.2, "Wait, stop.")],
        policy=ScriptedModel().when(user_said("stop"), say="Okay.").otherwise(say=LONG_REPLY),
    )


SHOULD = judged(M1="rule 3", M2="pass", L1="pass")
NOT_VARIED = {
    "a starting history": "the entrypoint owns its context",
    "a reply voiced in two parts": "the realtime entrypoint owns its agent and voice",
}
