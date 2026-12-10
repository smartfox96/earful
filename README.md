# Earful

Deterministic regression tests for Python voice agents built with LiveKit Agents or Pipecat.

A voice agent can sound fine in a demo and still book a table twice or keep talking over
the caller. These failures live in timing: an interruption that lands while a tool is
running, a write that commits after its caller gave up.

Earful runs a LiveKit `AgentSession` or a Pipecat pipeline — from an agent/bot factory or
your unmodified `entrypoint(ctx)` / `run_bot(transport, runner_args)` — on a virtual clock
against a scripted user, model, voice (or realtime speech-to-speech server) and fake
backend, and records everything that happened in a ledger. It checks seven contracts plus
custom temporal expectations (`expect`) and zero-config metamorphic relations
(`metamorphic`), searches nearby timings, backend faults and provider faults for a run
that breaks one, compares implementations or framework releases (`earful diff`), and
reduces what it finds to a small case that replays the same way every time.

[![The report of a failing run. The timeline shows one table booked twice: the first write commits after its caller stopped waiting, and the retry commits a second.](https://raw.githubusercontent.com/smartfox96/earful/main/docs/img/report-booking.png)](https://smartfox96.github.io/earful/booking.html)

A failing test leaves a report: one HTML page with the run as a timeline, the verdict of
each contract and every event. The picture is the failure the quickstart below finds.
[Open that report](https://smartfox96.github.io/earful/booking.html) and select a verdict to see what it rests on.
The same view shows [a lost LiveKit tool result](https://smartfox96.github.io/earful/livekit-3702.html)
and [a cough that silences a Pipecat tool reply](https://smartfox96.github.io/earful/pipecat-5823.html).

The user, the model and the voice are scripted, so a test shows a failure only in
behaviour its script models. The quickstart finds a double booking because its scripted
model tries a failed tool call again.

For Pipecat, use Python 3.11 or later and `pip install "earful[pipecat]"`. The
[Pipecat quickstart](https://github.com/smartfox96/earful/blob/main/docs/pipecat.md)
walks through running a greeting in pytest and inspecting its ledger from the command line.

## Quickstart

This LiveKit example takes ten minutes on Python 3.10 or later, with pytest installed.
The two files below are in
[`examples/booking`](https://github.com/smartfox96/earful/tree/main/examples/booking). The output shown is from livekit-agents 1.9.1.

```bash
pip install "earful[livekit]"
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
E       earful.core.checker.report.ContractFailure: booking on livekit-agents 1.9.1: 1050 cases tried, 1050 judged, 1 contract rule(s) broken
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
it hears back, the model is told the tool failed and tries again.

The [LiveKit Q&A example](https://github.com/smartfox96/earful/tree/main/examples/qa)
tests a documentation assistant that retrieves an answer, stops when the caller
interrupts, and flags the article for review using an idempotent ticket service.

**4. Look at it.** The failure names a report. Open it in a browser:

```bash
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
earful replay failures/lk-1.9.1.booking.A2-rule --expect reproduced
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
earful replay failures/lk-1.9.1.booking.A2-rule --expect clean    # the kept failure is gone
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

## Testing an existing entrypoint without refactoring

Start with the function your worker already runs. For a Pipecat pipeline, use its
file and coroutine name, such as `earful init bot.py:run_bot`.

```bash
earful init agent:entrypoint -o test_refund.py
```

In the generated file, describe the conversation and the service your refund tool calls.
The second turn interrupts the reply 0.4 seconds into playout.

```python
from earful.livekit import Case, HttpRoute, RecordedModel, Turn
from agent import entrypoint


def refund():
    return Case(
        name="refund",
        entrypoint=entrypoint,
        http=[HttpRoute("POST", "/refunds", intent="refund", response={"accepted": True})],
        speeches=[
            Turn("Refund order A1, please."),
            Turn("Wait, cancel that refund.", barge_in=0.4, retires=("refund",)),
        ],
        policy=RecordedModel("refund.cassette.json"),
    )
```

Point the generated tests at `refund`. Record the replies once with your model
credentials. The quick search then runs locally against the cassette.

```bash
earful record test_refund:refund
earful search test_refund:refund --quick
pytest --earful-preset=quick
```

## With a coding assistant

Earful is new, so an assistant such as Claude Code or Cursor has not seen its API and
will guess at it. [`skills/earful/SKILL.md`](https://github.com/smartfox96/earful/blob/main/skills/earful/SKILL.md) is one page that tells
it how to write and read an Earful test. Copy it to where your assistant keeps its skills
or rules (`.claude/skills/earful/SKILL.md` for Claude Code, a file under `.cursor/rules/`
for Cursor), then ask for a test of your agent.

## What is checked

Each contract is decided from the ledger alone ([`docs/contracts.md`](https://github.com/smartfox96/earful/blob/main/docs/contracts.md)).

| | Contract | It fails when |
| --- | --- | --- |
| A1 | Retired intent | The user cancels or corrects something and a new write for it starts anyway |
| A2 | One logical effect | One request leaves more durable effects than it was allowed |
| A3 | Truthful confirmation | The user hears that something succeeded before the backend recorded it |
| M1 | Played vs. remembered | What the agent remembers saying is not what was played |
| M2 | Turn integrity | A model call is not shown the conversation that happened |
| L1 | Progress | A turn that is owed a reply does not get one in time, or the run stalls before settling |
| L2 | Interruption | The agent is audible while the user holds the floor |

A verdict is pass or fail, or, when it cannot be judged, not exercised (nothing to judge)
or unobservable (evidence lost), with a code that says why. A failed contract is evidence about one run
against what the test declared. `docs/contracts.md` says how to decide whether it is
a defect of the framework, of the application or of the test.

Beyond single-scenario contract checks:

- **Unmodified entrypoints and realtime speech-to-speech:** pass `entrypoint=` to `Case`
  to run your real `entrypoint(ctx)` (LiveKit, including `RealtimeModel`) or
  `run_bot(transport, runner_args)` (Pipecat, including `OpenAIRealtimeLLMService`) inside
  an in-memory room or transport with providers substituted in place.
- **Declared context transforms (`ContextPolicy`, `mark_context`):** tell M1 and M2 about
  sliding windows, PII redaction, synthetic turns/tools, compacted tool outputs or fresh
  handoffs so intentional transforms stay distinct from dropped turns.
- **Temporal expectations (`expect`), provider faults, metamorphic checks and diffs:** add
  domain rules over ledger traces with `expect(...)`, inject STT/TTS/end-of-turn faults
  with `--fault-profile providers` or `--fault-profile all`, run zero-config
  `noise-invariance` and `retry-idempotency` sweeps with `metamorphic` / `--metamorphic`,
  and find regressions across two scenarios, ledgers or Python environments with
  `earful diff`.

## What it is not

Earful does not grade conversations, prompts, recognition accuracy or voice quality. The
model, the recognizer and the voice are scripted, so it says nothing about how a real
provider behaves. Playout is what a simulated sink consumed: it does not measure a
network, a client buffer or what a caller heard. It does not record production calls.
[`docs/limits.md`](https://github.com/smartfox96/earful/blob/main/docs/limits.md) lists every limit in one place.

## Four known defects, reproduced

The same search and contracts check these cases on the supported LiveKit and Pipecat
releases. The case pages record real-clock runs with `earful crosscheck`.

| Issue | What happens | Fails on | Passes on |
| --- | --- | --- | --- |
| [livekit/agents#3702](https://github.com/smartfox96/earful/blob/main/docs/cases/3702-tool-result-lost-on-interruption.md) | A tool result is lost when its reply is interrupted, and the booking is made twice | 1.5.6, 1.5.7, 1.6.5 | 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1 |
| [livekit/agents#5509](https://github.com/smartfox96/earful/blob/main/docs/cases/5509-reply-starts-over-new-turn.md) | A reply starts playing after the user has begun a new turn | 1.5.6 | 1.5.7, 1.6.5, 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1 |
| [livekit/agents#6569](https://github.com/smartfox96/earful/blob/main/docs/cases/6569-realtime-tool-result-lost-on-interruption.md) | An interrupted realtime response retains the call, loses the tool result and books again | 1.5.6, 1.5.7, 1.6.5, 1.6.6 | 1.8.12, 1.8.13, 1.9.0, 1.9.1 |
| [pipecat-ai/pipecat#5823](https://github.com/smartfox96/earful/blob/main/docs/cases/5823-cough-silences-tool-reply.md) | A cough interrupts a booking and the caller hears no reply after it commits | 1.16.0, 1.17.0 | none |

The kept cases are in the repository, under `tests/bundles/`, and are not part of the
installed package. From a checkout:

```bash
earful replay tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule
earful report tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule -o report.html
```

## Supported

livekit-agents 1.5.6, 1.5.7, 1.6.5, 1.6.6, 1.8.12, 1.8.13, 1.9.0 and 1.9.1, on Linux and macOS,
Python 3.10 to 3.14. pipecat-ai 1.16.0, 1.17.0, on Linux and macOS, Python 3.11 to 3.13.
[`docs/compatibility.md`](https://github.com/smartfox96/earful/blob/main/docs/compatibility.md) has the exact dependency sets
and what CI runs for each.

## Documentation

| Page | What it covers |
| --- | --- |
| [`docs/testing.md`](https://github.com/smartfox96/earful/blob/main/docs/testing.md) | Writing a test: scenarios, entrypoints, realtime, `expect`, `ContextPolicy`, pytest, the command line, the real clock |
| [`docs/pipecat.md`](https://github.com/smartfox96/earful/blob/main/docs/pipecat.md) | Running a Pipecat scenario, unmodified `run_bot` entrypoints, realtime and turn detection |
| [`docs/scripting.md`](https://github.com/smartfox96/earful/blob/main/docs/scripting.md) | Scripting the model so it behaves as a real one does: retries, replies that only call a tool, cancellations |
| [`docs/adapters.md`](https://github.com/smartfox96/earful/blob/main/docs/adapters.md) | Writing an adapter for another framework |
| [`docs/api.md`](https://github.com/smartfox96/earful/blob/main/docs/api.md) | Every public name, the `earful` command's options and the pytest plugin |
| [`docs/troubleshooting.md`](https://github.com/smartfox96/earful/blob/main/docs/troubleshooting.md) | The messages Earful prints, with the cause of each and what to do |
| [`docs/report.md`](https://github.com/smartfox96/earful/blob/main/docs/report.md) | The HTML report, lane by lane |
| [`docs/contracts.md`](https://github.com/smartfox96/earful/blob/main/docs/contracts.md) | The seven contracts, `expect`, `metamorphic`, `diff`, their evidence and their policies |
| [`docs/search.md`](https://github.com/smartfox96/earful/blob/main/docs/search.md) | The search, backend and provider faults, reduction of a failing case, and the bundle that is kept |
| [`docs/ledger.md`](https://github.com/smartfox96/earful/blob/main/docs/ledger.md) | Every event in an `earful.ledger/2` ledger, explicit lineage, and what makes a run valid |
| [`docs/compatibility.md`](https://github.com/smartfox96/earful/blob/main/docs/compatibility.md) | Supported releases and what is tested |
| [`docs/limits.md`](https://github.com/smartfox96/earful/blob/main/docs/limits.md) | What Earful does not do and what it cannot see |
| [`docs/glossary.md`](https://github.com/smartfox96/earful/blob/main/docs/glossary.md) | The terms the pages, the command and the reports use |
| [`CHANGELOG.md`](https://github.com/smartfox96/earful/blob/main/CHANGELOG.md) | What changed in each release |

## Layout

- `src/earful/core/` is the portable part: ledger (`earful.ledger/2`), validator, contract
  checker (`earful.contracts/3`), `ContextPolicy`, temporal expectations (`expect`),
  metamorphic checks, differential search, effect backend, case format, search, shrinker,
  bundle, report. It imports no framework.
- `src/earful/scripted/` is what every adapter shares: the virtual clock and deterministic
  entropy, scripted user, model, voice and realtime server. It imports no framework either.
- `src/earful/livekit/` is the LiveKit adapter: scripted providers, in-memory entrypoint
  container, realtime bridge, tool witness, clocked sink, harness.
- `src/earful/pipecat/` runs scripted providers, in-memory `run_bot` entrypoints, realtime
  bridge and a clocked output transport through a Pipecat pipeline.
- `examples/` holds the quickstart and the same bot for Pipecat. `tests/golden/` and
  `tests/bundles/` hold the reference ledgers and the four kept failures.

## Contributing

[`CONTRIBUTING.md`](https://github.com/smartfox96/earful/blob/main/CONTRIBUTING.md) covers setup, the checks and the rules the code
keeps. Apache-2.0.
