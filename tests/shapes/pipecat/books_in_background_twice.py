"""A detached booking task makes two writes while the bot is still speaking."""

import asyncio

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, Intent, ScriptedModel, UserSpeech, effect, tool_returned
from shapes.corpus import judged


def bot(llm):
    tasks = set()

    async def book(params):
        async def book_and_retry():
            await effect("book")
            await asyncio.sleep(0.3)
            await effect("book")

        task = asyncio.create_task(book_and_retry())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        await params.result_callback("Booking started.")

    llm.register_function("book", book)
    return LLMContext()


def case() -> Case:
    return Case(
        "books_in_background_twice",
        bot,
        [UserSpeech(0.5, 1.5, "Book a table.")],
        ScriptedModel()
        .when(tool_returned(), say="I have sent the request. Please hold.")
        .otherwise(call="book"),
        intents=[Intent("book", tools=("book",))],
    )


SHOULD = judged(A2="rule")
