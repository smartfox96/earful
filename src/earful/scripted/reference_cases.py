"""Reference conversations shared by the LiveKit and Pipecat adapters."""

from __future__ import annotations

from dataclasses import dataclass

from .case import Intent
from .playbook import ScriptedModel, tool_returned, tool_succeeded, user_ever_said, user_said
from .world import UserSpeech

LONG_REPLY = (
    "Tonight we have a roasted squash soup to start then grilled sea bass with lemon "
    "butter or a slow braised short rib and for dessert a dark chocolate tart"
)
BOOKING_ACK = (
    "One moment while I book that table for you and get everything confirmed with the "
    "restaurant for tonight"
)
BOOKING_INTENT = "book-table-1"
BOOKING_CALL = ("create_reservation", {"party_size": 6})
BOOKING_INTENTS = (Intent(BOOKING_INTENT, tools=("create_reservation",)),)
BOOKING_SPEECH = UserSpeech(0.5, 2.5, "Book a table for six tonight.")


@dataclass(frozen=True)
class ReferenceSpec:
    speeches: tuple[UserSpeech, ...]
    policy: ScriptedModel
    intents: tuple[Intent, ...] = ()
    hangup: float | None = None
    drain_delay: float = 5.0
    uses_tool: bool = False
    word_timestamps: bool | None = None


def _booking(confirmation: str) -> ScriptedModel:
    return (
        ScriptedModel()
        .when(tool_succeeded(), say=confirmation, claims=[BOOKING_INTENT])
        .otherwise(say="One moment.", call=BOOKING_CALL)
    )


REFERENCES = {
    "greeting": ReferenceSpec(
        speeches=(UserSpeech(0.5, 1.0, "Hello."),),
        policy=ScriptedModel().otherwise(say="Good morning. How can I help you today?"),
    ),
    "reserve_table": ReferenceSpec(
        speeches=(BOOKING_SPEECH,),
        policy=_booking("Your table is booked."),
        intents=BOOKING_INTENTS,
        uses_tool=True,
    ),
    "barge_in_mid_word": ReferenceSpec(
        speeches=(
            UserSpeech(0.5, 2.5, "Tell me about the menu."),
            UserSpeech(5.0, 6.0, "Stop."),
        ),
        policy=ScriptedModel()
        .when(user_said("stop"), say="Okay, stopping.")
        .when(user_said("menu"), say=LONG_REPLY, ttft=0.1, duration=0.4)
        .otherwise(say="Sorry, could you repeat that?"),
        word_timestamps=True,
    ),
    "hangs_up": ReferenceSpec(
        speeches=(BOOKING_SPEECH,),
        policy=_booking("Your table for six is booked."),
        intents=BOOKING_INTENTS,
        hangup=5.0,
        uses_tool=True,
    ),
    "book_then_interrupt": ReferenceSpec(
        speeches=(
            BOOKING_SPEECH,
            UserSpeech(5.0, 6.0, "Is the table by the window?"),
        ),
        # The historical LiveKit case retries only when the tool result is absent.
        policy=ScriptedModel()
        .when(tool_returned(), say="Your table is booked.", claims=[BOOKING_INTENT])
        .when(user_ever_said("table"), say=BOOKING_ACK, call=BOOKING_CALL)
        .otherwise(say="How can I help?"),
        intents=BOOKING_INTENTS,
        drain_delay=12.0,
        uses_tool=True,
        word_timestamps=True,
    ),
}
