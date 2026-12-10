"""A direct function advertised on the context is registered and called by Pipecat."""

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import FunctionCallParams

from earful.pipecat import Case, Intent, ScriptedModel, UserSpeech, effect, tool_returned
from shapes.corpus import judged


async def book(params: FunctionCallParams, party: int) -> None:
    """Reserve a table for the party."""
    receipt = await effect("book", {"party": party})
    await params.result_callback(receipt)


def case() -> Case:
    return Case(
        "direct_function_tool",
        lambda _: LLMContext(tools=[book]),
        [UserSpeech(0.5, 1.5, "Book for four.")],
        ScriptedModel()
        .when(tool_returned(), say="Your table is booked.", claims=["book"])
        .otherwise(call=("book", {"party": 4})),
        intents=[Intent("book", tools=("book",))],
    )


SHOULD = judged(A2="pass", A3="pass", M2="pass")
