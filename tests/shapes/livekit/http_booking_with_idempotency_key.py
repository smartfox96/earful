"""An HTTP booking reads the response stream and retries a committed write by key."""

import json

import aiohttp
import livekit.agents as lk

from earful.livekit import Case, Fault, HttpRoute, ScriptedModel, UserSpeech, tool_succeeded
from shapes.corpus import judged

URL = "https://bistro.example/bookings"


def booking_case(name: str, *, bypass: bool = False) -> Case:
    class Host(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Take reservations.")
            self.bookings = 0

        @lk.function_tool
        async def book(self) -> str:
            """Reserve a table."""
            if bypass:
                self.bookings += 1
                return "R1"
            async with (
                aiohttp.ClientSession() as client,
                client.post(URL, headers={"Idempotency-Key": "table"}) as response,
            ):
                response.raise_for_status()
                return str(json.loads(await response.content.read())["receipt"])

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[None] = lk.AgentSession(llm="openai/gpt-4o-mini")
        await session.start(Host(), room=ctx.room)

    return Case(
        name,
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Book a table.")],
        http=[HttpRoute("POST", URL, intent="book", tools=("book",))],
        backend_mode="keyed",
        faults=[] if bypass else [Fault("http.connection_reset", 1, 0.1)],
        policy=ScriptedModel()
        .when(tool_succeeded("book"), say="Your table is booked.", claims=["book"])
        .otherwise(call="book"),
    )


def case() -> Case:
    return booking_case("http_booking_with_idempotency_key")


SHOULD = judged(A2="pass", A3="pass", M1="pass", M2="pass", L1="pass")
NOT_VARIED = {
    "a starting history": "the entrypoint owns its context",
    "a reply voiced in two parts": "the entrypoint owns its agent and voice hook",
}
