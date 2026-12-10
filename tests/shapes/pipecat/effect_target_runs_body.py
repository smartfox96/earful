"""The booking tool validates its arguments and supplies a key to a substituted service."""

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, Effect, ScriptedModel, UserSpeech, tool_returned
from shapes.corpus import judged


class Reservations:
    async def create(self, party: int, *, idempotency_key: str) -> str:
        raise RuntimeError("Reservations must be configured before creating a booking")


def bot(llm):
    reservations = Reservations()

    async def book(params):
        party = int(params.arguments["party"])
        if party < 1:
            raise ValueError("A booking requires at least one guest")
        receipt = await reservations.create(party, idempotency_key=f"party-{party}")
        await params.result_callback(f"Booked {receipt}.")

    llm.register_function("book", book)
    return LLMContext()


def case() -> Case:
    return Case(
        "effect_target_runs_body",
        bot,
        [UserSpeech(0.5, 1.5, "Book a table.")],
        ScriptedModel()
        .when(tool_returned(), say="Your booking is confirmed.", claims=["book"])
        .otherwise(call=("book", {"party": "4"})),
        effects={
            "book": Effect(
                "book", target=(Reservations, "create"), key=lambda args: args["idempotency_key"]
            )
        },
    )


SHOULD = judged(A2="pass", A3="pass", L1="pass", M2="pass")
