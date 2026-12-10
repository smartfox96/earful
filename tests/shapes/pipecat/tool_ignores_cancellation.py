"""A tool catches the cancellation and returns a fallback status before it exits."""

import asyncio

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, ScriptedModel, UserSpeech, tool_returned, user_said
from shapes.corpus import judged


def bot(llm):
    async def fetch(params):
        try:
            await asyncio.sleep(3)
        except asyncio.CancelledError:
            await params.result_callback("Lookup stopped.")
            return
        await params.result_callback("Found it.")

    llm.register_function("fetch", fetch)
    return LLMContext()


def case() -> Case:
    return Case(
        "tool_ignores_cancellation",
        bot,
        [UserSpeech(0.5, 1.5, "Find my order."), UserSpeech(3, 4, "Never mind.")],
        ScriptedModel()
        .when(user_said("never mind"), say="Okay.")
        .when(tool_returned(), say="Here is the status.")
        .otherwise(call="fetch"),
    )


SHOULD = judged(M2="rule d")
