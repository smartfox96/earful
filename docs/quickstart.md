# LiveKit booking quickstart

Use Python 3.10 or later. This LiveKit example runs a reservation and searches
for a retry that books twice.
The two files below are in
[`examples/booking`](https://github.com/smartfox96/earful/tree/main/examples/booking). The output shown is from livekit-agents 1.9.2.

```bash
pip install "earful[livekit]" pytest
```

`[livekit]` installs livekit-agents alongside, within the supported version range.

**1. An agent.** This one takes restaurant bookings. It is handed the service it books
with and knows nothing of Earful. Save it as `agent.py`.

<!-- examples/booking/agent.py -->
```python
"""A restaurant booking agent, as an application would write it. Nothing here knows of
Earful: the agent is handed the service it books with."""

from typing import Protocol

import livekit.agents as lk


class Reservations(Protocol):
    """The reservation service, as the agent uses it."""

    async def create(self, party_size: int, *, idempotency_key: str | None = None) -> str:
        """Book a table and return the confirmation number."""
        ...


class BookingAgent(lk.Agent):
    def __init__(self, reservations: Reservations) -> None:
        super().__init__(instructions="You take reservations for a restaurant.")
        self._reservations = reservations

    @lk.function_tool
    async def create_reservation(self, party_size: int) -> str:
        """Book a table for tonight.

        Args:
            party_size: Number of guests
        """
        confirmation = await self._reservations.create(party_size)
        return f"Booked. Confirmation {confirmation}."
```

**2. A test.** A stand-in for the reservation service, a scripted model, one user turn,
and two tests. Save it as `test_booking.py`.

<!-- examples/booking/test_booking.py -->
```python
"""One conversation with the booking agent, run as written and then searched."""

from agent import BookingAgent

from earful import effect
from earful.livekit import (
    Case,
    Intent,
    ScriptedModel,
    UserSpeech,
    tool_failed,
    tool_succeeded,
    user_ever_said,
)


class FakeReservations:
    """Stands in for the reservation service. A booking is one write to Earful's backend,
    which a search makes slow, failing or lossy."""

    async def create(self, party_size: int, *, idempotency_key: str | None = None) -> str:
        return await effect("book-table", {"party_size": party_size}, key=idempotency_key)


# The scripted model. It books when asked, tries once more if the tool fails, and tells
# the user the table is booked only after a call that succeeded.
BOOK = ("create_reservation", {"party_size": 4})
model = (
    ScriptedModel()
    .when(tool_succeeded(), say="Your table for four is booked.", claims=["book-table"])
    .when(
        tool_failed() & (lambda context: len(context.tool_results) >= 2),
        say="Sorry, I could not book that. Please call the restaurant.",
    )
    .when(tool_failed(), say="One moment, let me try that again.", call=BOOK)
    .when(user_ever_said("table"), say="Let me book that for you.", call=BOOK)
    .otherwise(say="How can I help?")
)


def booking() -> Case:
    return Case(
        name="booking",
        agent=lambda: BookingAgent(FakeReservations()),
        speeches=[UserSpeech(start=0.5, end=2.5, transcript="A table for four tonight, please.")],
        policy=model,
        intents=[Intent("book-table")],  # what the user wants done, once
        backend_mode="keyed",  # the service honours an idempotency key, if it is sent one
    )


def test_the_conversation_as_written(earful):
    earful.run(booking).assert_contracts()


def test_every_timing_and_fault_near_it(earful):
    earful.explore(booking).assert_contracts()
```

**3. Run it.**

```bash
pytest
```

The conversation as written passes. The search fails, in about half a minute:

```
test_booking.py .F                                                       [100%]

=================================== FAILURES ===================================
_____________________ test_every_timing_and_fault_near_it ______________________

earful = <earful.pytest_plugin.Earful object at 0x...>

    def test_every_timing_and_fault_near_it(earful):
>       earful.explore(booking).assert_contracts()
E       earful.core.checker.report.ContractFailure: booking on livekit-agents 1.9.2: 1050 cases tried, 1050 judged, 1 contract rule(s) broken
E       Earful built the session with scripted speech recognition, model replies, speech synthesis and silence-based turn detection. Application entry code was not run.
E           1110 run(s): 6 to find where to put things, 1046 for the cases, 58 to measure the failures
E           by contract: pass, fail, nothing to judge, evidence lost
E           A1      0     0  1050     0  Retired intent
E           A2    648   389    13     0  One logical effect
E           A3    961     0    89     0  Truthful confirmation
E           M1   1048     0     2     0  Played vs. remembered
E           M2   1050     0     0     0  Turn integrity
E           L1   1032     0    18     0  Progress
E           L2      0     0  1050     0  Interruption
E
E       A2/rule  in 389 case(s)  — Duplicate side effect
E           2 durable effects for 'book-table'; the scenario authorized 1
E           changed: backend.timeout 1, commit first
E           also by changing: backend.timeout 1, commit first + backend.latency 1; backend.timeout 1, commit first + backend.wait 1; backend.timeout 1, commit later; backend.timeout 1, commit later + backend.wait 1
E           breaks with backend.latency 1 under backend.timeout 1, commit first from 0.000 s (no case exists beyond it) to 30.190 s (still breaks where the search stopped)
E           breaks with backend.wait 1 under backend.timeout 1, commit first from 0.000 s (no case exists beyond it) to 30.000 s (still breaks where the search stopped)
E           breaks with backend.wait 1 under backend.timeout 1, commit later from 0.000 s (no case exists beyond it) to 30.000 s (still breaks where the search stopped)

test_booking.py:57: ContractFailure
------------------------------------ earful ------------------------------------
search 1 (booking) breaks A2/rule (Duplicate side effect): backend.timeout 1, commit first
    case    .earful/test_booking.py-test_every_timing_and_fault_near_it/search-1.booking.A2-rule.case.json
    ledger  .earful/test_booking.py-test_every_timing_and_fault_near_it/search-1.booking.A2-rule.ledger.jsonl
    report  .earful/test_booking.py-test_every_timing_and_fault_near_it/search-1.booking.A2-rule.html
=========================== short test summary info ============================
FAILED test_booking.py::test_every_timing_and_fault_near_it - earful.core.che...
========================= 1 failed, 1 passed =========================
```

Earful ran the conversation 1050 times, each with one time moved or one backend fault
added. In 389 of them the restaurant holds two bookings. The simplest is the first one
listed: the reservation service takes the booking, the agent's tool stops waiting before
it hears back, and the scripted model retries the failed call.

The [LiveKit Q&A example](https://github.com/smartfox96/earful/tree/main/examples/qa)
tests a documentation assistant that retrieves an answer, stops when the caller
interrupts, and flags the article for review using an idempotent ticket service. Run it
from its directory:

```bash
cd examples/qa
pytest
```

**4. Look at it.** The failure names a report. Open it in a browser:

```bash
# On macOS. On Linux, use xdg-open or open the file from your browser.
open .earful/test_booking.py-test_every_timing_and_fault_near_it/search-1.booking.A2-rule.html
```

The page is a timeline of that run. On the backend lane the first write commits at 3.0 s
(a filled diamond). A second later its caller stops waiting (a clock) and the tool raises
(a cross). The model tries again, and a second write commits at 4.6 s. Under Verdicts, A2
links to the two commits it rests on. [`docs/report.md`](https://github.com/smartfox96/earful/blob/main/docs/report.md) explains every
mark.

**5. Keep it.** Reduce the failure to the smallest case that still breaks the rule, and
save it:

```bash
earful search test_booking:booking --keep A2/rule --out failures
earful replay failures/lk-1.9.2.booking.A2-rule --expect reproduced
```

The kept case is the conversation as written with one fault: the first write times out
for its caller. It gives the same ledger, byte for byte, on every run.

**6. Fix it.** The service honours an idempotency key and the agent never sends one. In
`agent.py`:

```python
        confirmation = await self._reservations.create(
            party_size, idempotency_key=f"table-for-{party_size}"
        )
```

```bash
pytest                                                             # 2 passed
earful replay failures/lk-1.9.2.booking.A2-rule --expect clean    # the kept failure is gone
```

The kept failure is now a regression test: `earful replay --expect clean` fails if the
double booking ever comes back.

To test your own LiveKit agent, generate a first test from its tools.

```bash
earful init myapp.agent:SupportAgent    # writes test_support_agent.py
pytest test_support_agent.py
```

The generated test asks for a spoken reply and checks L1. Setup lists the tools visible
on the constructed agent. To test a durable write, name it with `--write TOOL`. The
generated scenario then checks the write, its confirmation and a retry. Declare the
idempotency key your service honours to make that retry safe.
[`docs/testing.md`](https://github.com/smartfox96/earful/blob/main/docs/testing.md) covers
the rest.

## A production agent

A worker in production is rarely a class that builds with no arguments. The worker below
is in [`examples/worker`](https://github.com/smartfox96/earful/tree/main/examples/worker).
Its entrypoint reads a menu over HTTP before the session starts, its agent needs an order
to be built, and its tool writes through a client of its own. Save it as `worker.py`.

<!-- examples/worker/worker.py -->
```python
"""A drive-through worker, as an application would write it. Nothing here knows of Earful:
it reads its menu over HTTP at startup, and its agent needs the order to be built."""

from dataclasses import dataclass, field

import aiohttp
import livekit.agents as lk

MENU_URL = "https://menu.example/v1/menu"


class Kitchen:
    """The kitchen's own client, which holds a connection the test cannot open."""

    async def send(self, items: list[str], *, idempotency_key: str) -> str:
        raise RuntimeError("no connection to the kitchen")


@dataclass
class Order:
    menu: list[str]
    kitchen: Kitchen
    items: list[str] = field(default_factory=list)


class DriveThruAgent(lk.Agent):
    def __init__(self, userdata: Order) -> None:
        super().__init__(instructions=f"You take orders. The menu: {', '.join(userdata.menu)}.")
        self._order = userdata

    @lk.function_tool
    async def place_order(self, item: str) -> str:
        """Send the order to the kitchen.

        Args:
            item: An item on the menu
        """
        self._order.items.append(item)
        ticket = await self._order.kitchen.send(
            self._order.items, idempotency_key=f"order-{'-'.join(self._order.items)}"
        )
        return f"Sent. Ticket {ticket}."


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    async with aiohttp.ClientSession() as http, http.get(MENU_URL) as response:
        menu = (await response.json())["items"]
    session: lk.AgentSession[Order] = lk.AgentSession(
        stt="deepgram/nova-3", llm="openai/gpt-4o-mini", tts="cartesia/sonic-2"
    )
    order = Order(menu=menu, kitchen=Kitchen())
    await session.start(agent=DriveThruAgent(userdata=order), room=ctx.room)
```

The test runs that entrypoint as it is and declares what the worker reaches for. Save it
as `test_worker.py` and run `pytest`. Both tests pass on livekit-agents 1.8.12 and later. On
an earlier release the search reports what that release leaves out of the model's context
when the caller hangs up (M2).

<!-- examples/worker/test_worker.py -->
```python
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
```

| The worker | The case |
| --- | --- |
| The agent's constructor needs arguments | `entrypoint=` runs the application's own setup, and that setup builds the agent. To test the agent alone, build it yourself: `agent=lambda: DriveThruAgent(userdata=Order(...))` |
| The entrypoint makes HTTP requests at startup, such as a health check, a profile or a menu | One read-only `HttpRoute` for each, with the response the worker expects. A request no route matches gets a 404 and makes the run invalid |
| A tool writes through an SDK, a database client or another async helper | `Effect(intent, target="module:Class.method")`. The tool body runs, and the call of the target is the write. A write over async HTTP is an `HttpRoute` with an `intent` |
| The entrypoint reads job, room or participant metadata | `job_metadata`, `room_metadata`, `participant_metadata` and `participant_attributes` |
| The worker has a prewarm function | `prewarm=`. An `AgentServer` or `WorkerOptions` passed as the entrypoint supplies its own |
| An SDK starts a daemon thread, for telemetry for example | `allow_daemon_threads=True`. A thread that wakes the event loop still makes the run invalid |
| The worker plays background audio | Nothing. `BackgroundAudioPlayer` plays no audio during a run |

`earful init` writes the first test from the entrypoint as well as from a class. A class
whose constructor needs real arguments is refused, since `earful init` builds it with
`None` for each. Name the entrypoint in that case:

```bash
earful init worker.py:entrypoint -o test_first.py
```

```text
earful: warning: startup stopped before tool discovery completed (ContentTypeError: 404, message='Attempt to decode JSON with unexpected mimetype: text/plain; charset=utf-8', url='https://menu.example/v1/menu')
```

This warning names a URL the entrypoint asked for at startup. Add an `HttpRoute` for it
to the generated case, and add the worker's tools to the scripted model by hand.

The same declarations work on a Pipecat `Case`, which takes the bot's coroutine as
`entrypoint=` ([`docs/pipecat.md`](https://github.com/smartfox96/earful/blob/main/docs/pipecat.md#unmodified-entrypoints-realtime-and-context-policy)).
[`docs/troubleshooting.md`](https://github.com/smartfox96/earful/blob/main/docs/troubleshooting.md#http-requests-cassettes-and-entrypoint-setup)
lists what a run prints when a request, a socket or a thread has no declaration.
