"""A reservation tool classifies its party in a scratch model context before booking."""

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import FunctionCallParams, LLMService

from earful.pipecat import (
    Case,
    Intent,
    ScriptedModel,
    UserSpeech,
    effect,
    tool_succeeded,
    user_said,
)
from shapes.corpus import judged

BOOKING = "book-table"


def bot(llm: LLMService) -> LLMContext:
    async def book(params: FunctionCallParams) -> None:
        size = params.arguments["party_size"]
        scratch = LLMContext([{"role": "user", "content": f"Classify a party of {size}."}])
        label = await params.llm.run_inference(scratch, system_instruction="Answer LARGE or SMALL.")
        if label != "LARGE":
            raise ValueError(f"expected a large party, got {label!r}")
        receipt = await effect(BOOKING, {"party_size": size, "size": label})
        await params.result_callback(f"Reservation {receipt} confirmed.")

    llm.register_function("book", book)
    return LLMContext()


def case() -> Case:
    return Case(
        name="side_question_to_the_model",
        bot=bot,
        speeches=[UserSpeech(0.5, 2.5, "Book a table for six tonight.")],
        policy=ScriptedModel()
        .when(user_said("Classify"), say="LARGE")
        .when(tool_succeeded(), say="Your table is booked.", claims=[BOOKING])
        .otherwise(say="One moment.", call=("book", {"party_size": 6})),
        intents=[Intent(BOOKING, tools=("book",))],
    )


SHOULD = judged(A2="pass", A3="pass", M1="pass", M2="pass", L1="pass")
