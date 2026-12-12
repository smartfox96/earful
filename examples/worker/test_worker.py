"""The worker's own entrypoint, run as it is and then searched."""

from worker import MENU_URL, entrypoint

from earful.livekit import (
    Case,
    Effect,
    HttpRoute,
    ScriptedModel,
    Turn,
    tool_failed,
    tool_succeeded,
    user_ever_said,
)

ORDER = ("place_order", {"item": "burger"})
model = (
    ScriptedModel()
    .when(tool_succeeded(), say="Your burger is on its way.", claims=["send-order"])
    .when(tool_failed(), say="Sorry, the kitchen did not answer.")
    .when(user_ever_said("burger"), say="One burger, coming up.", call=ORDER)
    .otherwise(say="What can I get you?")
)


def order() -> Case:
    return Case(
        name="order",
        entrypoint=entrypoint,  # the application builds its own agent, with its arguments
        speeches=[Turn("A burger, please.")],
        policy=model,
        # What the entrypoint reads at startup, before the session starts.
        http=[HttpRoute("GET", MENU_URL, response={"items": ["burger", "fries"]})],
        # The tool body runs. The call of Kitchen.send inside it is the durable write.
        effects={
            "place_order": Effect(
                "send-order",
                target="worker:Kitchen.send",
                key=lambda args: args["idempotency_key"],
            )
        },
        backend_mode="keyed",  # the kitchen honours an idempotency key
    )


def test_the_conversation_as_written(earful):
    earful.run(order).assert_contracts()


def test_every_timing_and_fault_near_it(earful):
    earful.explore(order).assert_contracts()
