"""A bot whose tool waits for a flag a timer sets, yielding with asyncio.sleep(0) between
looks, which works on a real event loop."""

from __future__ import annotations

import asyncio

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, ScriptedModel, UserSpeech, tool_returned, user_ever_said
from shapes.corpus import ends_within, judged


def bot(llm):
    async def look_up(params):
        done = []
        asyncio.get_running_loop().call_later(0.2, done.append, 1)
        while not done:
            await asyncio.sleep(0)
        await params.result_callback("found")

    llm.register_function("look_up", look_up)
    return LLMContext()


def case() -> Case:
    return Case(
        name="polls_with_sleep_zero",
        bot=bot,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Please look it up.")],
        policy=ScriptedModel()
        .when(tool_returned(), say="Found it.")
        .when(user_ever_said("look"), say="One moment.", call="look_up")
        .otherwise(say="Hello there."),
    )


SHOULD = ends_within(20, judged())
