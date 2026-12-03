"""A booking tool bypasses the declared HTTP route and still confirms success."""

from earful.livekit import Case
from shapes.corpus import judged
from shapes.livekit.http_booking_with_idempotency_key import NOT_VARIED as ENTRYPOINT_VARIATIONS
from shapes.livekit.http_booking_with_idempotency_key import booking_case


def case() -> Case:
    return booking_case("http_tool_bypasses_declared_route", bypass=True)


SHOULD = judged(A2="unobservable", A3="unobservable", M1="pass", M2="pass", L1="pass")

NOT_VARIED = ENTRYPOINT_VARIATIONS
