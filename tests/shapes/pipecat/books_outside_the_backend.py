"""The tool writes its bookings to a local list, outside the backend Earful observes."""

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, Intent, ScriptedModel, UserSpeech, tool_returned
from shapes.corpus import judged


def bot(llm):
    bookings = []

    async def book(params):
        bookings.append(params.arguments["party"])
        await params.result_callback("Local reservation confirmed.")

    llm.register_function("book", book)
    return LLMContext()


def case() -> Case:
    return Case(
        "books_outside_the_backend",
        bot,
        [UserSpeech(0.5, 1.5, "Book a table.")],
        ScriptedModel()
        .when(tool_returned(), say="Your table is booked.", claims=["book"])
        .otherwise(call=("book", {"party": 4})),
        intents=[Intent("book", tools=("book",))],
    )


SHOULD = judged(A2="unobservable", A3="unobservable")
