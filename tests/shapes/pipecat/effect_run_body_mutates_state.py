"""A durable confirmation also updates the application's in-memory order state."""

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, Effect, ScriptedModel, UserSpeech, tool_returned, user_said
from shapes.corpus import judged


def bot(llm):
    order = {"confirmed": False}

    async def confirm(params):
        order["confirmed"] = True
        await params.result_callback("Saved.")

    async def status(params):
        assert order["confirmed"]
        await params.result_callback("Confirmed.")

    llm.register_function("confirm", confirm)
    llm.register_function("status", status)
    return LLMContext()


def case() -> Case:
    return Case(
        "effect_run_body_mutates_state",
        bot,
        [UserSpeech(0.5, 1.5, "Confirm my order."), UserSpeech(5, 6, "Is it confirmed?")],
        ScriptedModel()
        .when(tool_returned("status"), say="Yes.")
        .when(user_said("is it"), call="status")
        .when(tool_returned("confirm"), say="It is confirmed.", claims=["confirm-order"])
        .otherwise(call="confirm"),
        effects={"confirm": Effect("confirm-order", run_body=True)},
    )


SHOULD = judged(A2="pass", A3="pass", L1="pass", M2="pass")
