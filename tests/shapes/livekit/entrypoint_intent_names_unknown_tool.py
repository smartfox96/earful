"""An entrypoint declares a write against a tool name it never registers."""

from dataclasses import replace

from earful.livekit import Case
from shapes.corpus import refused
from shapes.livekit.http_booking_with_idempotency_key import NOT_VARIED as ENTRYPOINT_VARIATIONS
from shapes.livekit.http_booking_with_idempotency_key import booking_case


def case() -> Case:
    made = booking_case("entrypoint_intent_names_unknown_tool", bypass=True)
    made.http = [replace(made.http[0], tools=("cretae_booking",))]
    return made


SHOULD = refused("cretae_booking")

NOT_VARIED = ENTRYPOINT_VARIATIONS
