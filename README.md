# Earful

Test Python voice agents built with LiveKit Agents or Pipecat. Find timing failures
such as a booking that commits twice after a timeout or a reply that starts over
the caller.

Earful runs your agent on a virtual clock with scripted speech and model replies.
It searches nearby timings and faults, saves a case you can replay, and draws the
events that explain the failure.

[![Booking failure timeline with two highlighted backend commits for one reservation](https://raw.githubusercontent.com/smartfox96/earful/main/docs/img/report-booking.png)](https://smartfox96.github.io/earful/booking.html#f1-1)

## Live interactive failure reports

| Case | Failure timeline | Affected releases tested | Repaired releases tested |
| --- | --- | --- | --- |
| Quickstart booking | [A timeout and retry book the same table twice](https://smartfox96.github.io/earful/booking.html) | Application retry logic | |
| [livekit/agents#3702](https://github.com/smartfox96/earful/blob/main/docs/cases/3702-tool-result-lost-on-interruption.md) | [A lost tool result leads to a duplicate booking](https://smartfox96.github.io/earful/livekit-3702.html) | 1.5.6, 1.5.7, 1.6.5 | 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1, 1.9.2 |
| [livekit/agents#5509](https://github.com/smartfox96/earful/blob/main/docs/cases/5509-reply-starts-over-new-turn.md) | [A stale reply starts over a new user turn](https://smartfox96.github.io/earful/livekit-5509.html) | 1.5.6 | 1.5.7, 1.6.5, 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1, 1.9.2 |
| [livekit/agents#6569](https://github.com/smartfox96/earful/blob/main/docs/cases/6569-realtime-tool-result-lost-on-interruption.md) | [An interrupted realtime response loses the tool result and books twice](https://smartfox96.github.io/earful/livekit-6569.html) | 1.5.6, 1.5.7, 1.6.5, 1.6.6 | 1.8.12, 1.8.13, 1.9.0, 1.9.1, 1.9.2 |
| [pipecat-ai/pipecat#5823](https://github.com/smartfox96/earful/blob/main/docs/cases/5823-cough-silences-tool-reply.md) | [A cough silences the reply after a booking commits](https://smartfox96.github.io/earful/pipecat-5823.html) | 1.16.0, 1.17.0, 1.18.0 | none |

## Two-minute setup with Claude Code or Cursor

Install Earful with the extra for your agent.

```bash
pip install "earful[livekit]" pytest
```

For Pipecat, run `pip install "earful[pipecat]" pytest`.

From your agent's repository, copy the [Earful skill](https://github.com/smartfox96/earful/blob/main/skills/earful/SKILL.md)
into the project skill directory for your assistant.

```bash
# Claude Code. For Cursor, use .cursor/skills/earful for the first line.
skill_dir=.claude/skills/earful
mkdir -p "$skill_dir"
curl -fsSL https://raw.githubusercontent.com/smartfox96/earful/main/skills/earful/SKILL.md -o "$skill_dir/SKILL.md"
```

Paste this into the assistant.

> Read the Earful skill and my agent entrypoint in `agent.py` or `bot.py`. Run
> `earful init` to scaffold a pytest test. Use `HttpRoute` for HTTP calls and
> `Effect(target=...)` for async service writes. Script a conversation with an
> interruption, then run a quick timing and fault search with
> `pytest --earful-preset=quick`. Show me any failure and its HTML report.

The user, the model and the voice are scripted, so a test shows a failure only in
behaviour its script models. The quickstart finds a double booking because its scripted
model tries a failed tool call again.

## Quickstart

1. **Install.** Use the LiveKit install above to run the booking example.
2. **Run the example.** In an empty directory, download the booking agent and its
   test, then run the search. It exits 1 because it finds a duplicate booking. Open
   `booking.html` in your browser.

   ```bash
   curl -fsSLO https://raw.githubusercontent.com/smartfox96/earful/main/examples/booking/agent.py
   curl -fsSLO https://raw.githubusercontent.com/smartfox96/earful/main/examples/booking/test_booking.py
   earful search test_booking:booking --quick --keep A2/rule --out failures
   earful report failures/lk-*.booking.A2-rule -o booking.html
   ```

3. **Test your own worker.** Run `earful init agent.py:entrypoint -o test_agent.py`
   from your project. For Pipecat, use `earful init bot.py:run_bot -o test_agent.py`.
   Keep your existing entrypoint. In the generated case, use `HttpRoute` for the
   write and add a second turn to interrupt the first reply.

   ```python
   from agent import entrypoint
   from earful.livekit import Case, HttpRoute, ScriptedModel, Turn
   from earful.livekit import tool_failed, tool_succeeded, user_said

   def booking():
       return Case(
           name="booking",
           entrypoint=entrypoint,
           http=[HttpRoute("POST", "/reservations", intent="book-table", response={"ok": True})],
           speeches=[
               Turn("Book a table for four."),
               Turn("Wait, can you check the time?", barge_in=0.4),
           ],
           policy=(
               ScriptedModel()
               .when(tool_succeeded(), say="Your table is booked.", claims=["book-table"])
               .when(tool_failed(), say="I could not book the table.")
               .when(
                   user_said("Book a table for four."),
                   say="I'll check availability and book a table for you.",
                   call=("create_reservation", {"party_size": 4}),
               )
               .otherwise(say="Let me check the time.")
           ),
       )
   ```

   Use your entrypoint's tool name, arguments, and route.

4. **Follow the full walkthrough.** The [LiveKit quickstart](https://github.com/smartfox96/earful/blob/main/docs/quickstart.md)
   scripts the booking, fixes the retry, and replays the kept case.
   The [Pipecat guide](https://github.com/smartfox96/earful/blob/main/docs/pipecat.md)
   walks through the same workflow for a pipeline.

## What Earful catches

| Failure | Contract |
| --- | --- |
| Write after cancellation | A1 Retired intent |
| Duplicate side effect | A2 One logical effect |
| Uncommitted confirmation | A3 Truthful confirmation |
| Heard speech missing from memory or unheard speech saved in memory | M1 Played vs. remembered |
| Dropped user turn or missing tool result | M2 Turn integrity |
| No reply within time budget or a stalled session | L1 Progress |
| Slow barge-in stop or speech over a user turn | L2 Interruption |

## Documentation

### Practical guides

| Page | What it covers |
| --- | --- |
| [`docs/quickstart.md`](https://github.com/smartfox96/earful/blob/main/docs/quickstart.md) | Run, inspect, fix, and replay the LiveKit booking failure |
| [`docs/testing.md`](https://github.com/smartfox96/earful/blob/main/docs/testing.md) | Write and run tests from pytest or the command line |
| [`docs/pipecat.md`](https://github.com/smartfox96/earful/blob/main/docs/pipecat.md) | Test a Pipecat bot or an existing pipeline entrypoint |
| [`docs/scripting.md`](https://github.com/smartfox96/earful/blob/main/docs/scripting.md) | Script tool calls, replies, retries, and interruptions |
| [`docs/report.md`](https://github.com/smartfox96/earful/blob/main/docs/report.md) | Read the HTML timeline and find the evidence for a verdict |
| [`docs/troubleshooting.md`](https://github.com/smartfox96/earful/blob/main/docs/troubleshooting.md) | Find the cause of a diagnostic and how to address it |
| [`docs/api.md`](https://github.com/smartfox96/earful/blob/main/docs/api.md) | Look up Python APIs, CLI flags, and pytest options |

### Formal specification & internals

| Page | What it covers |
| --- | --- |
| [`docs/contracts.md`](https://github.com/smartfox96/earful/blob/main/docs/contracts.md) | The contracts, their evidence, and their policies |
| [`docs/search.md`](https://github.com/smartfox96/earful/blob/main/docs/search.md) | Search placements, faults, reduction, and replay |
| [`docs/ledger.md`](https://github.com/smartfox96/earful/blob/main/docs/ledger.md) | Ledger events, lineage, and validity |
| [`docs/compatibility.md`](https://github.com/smartfox96/earful/blob/main/docs/compatibility.md) | Tested versions and platforms |
| [`docs/limits.md`](https://github.com/smartfox96/earful/blob/main/docs/limits.md) | What a scripted run can establish |
| [`docs/adapters.md`](https://github.com/smartfox96/earful/blob/main/docs/adapters.md) | Write an adapter for another framework |
| [`docs/glossary.md`](https://github.com/smartfox96/earful/blob/main/docs/glossary.md) | Terms used in cases, contracts, and reports |
| [`CHANGELOG.md`](https://github.com/smartfox96/earful/blob/main/CHANGELOG.md) | Changes by release |

On Linux and macOS, livekit-agents 1.5.6, 1.5.7, 1.6.5, 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1 and 1.9.2
run on Python 3.10 to 3.14. pipecat-ai 1.16.0, 1.17.0, 1.18.0, on Linux and macOS, Python 3.11 to 3.13.

[Contributing](https://github.com/smartfox96/earful/blob/main/CONTRIBUTING.md) · Apache-2.0
