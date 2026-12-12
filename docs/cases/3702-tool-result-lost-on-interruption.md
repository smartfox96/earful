# livekit/agents#3702: a tool result is lost when the reply is interrupted

[Live timeline](https://smartfox96.github.io/earful/livekit-3702.html)

Upstream issue: [livekit/agents#3702](https://github.com/livekit/agents/issues/3702),
"Tool Call Results Lost During User Interruption Leading to Duplicate Executions".
Upstream fix: [PR #6349](https://github.com/livekit/agents/pull/6349), "preserve
completed tool results in chat context on interruption", merged 13 July 2026 as
[`3ca2494`](https://github.com/livekit/agents/commit/3ca2494f166405d9910603bcebfee98f91d0d9a9).

Classification: framework defect. The maintainers accepted the report and merged a fix.

## Result

| livekit-agents | M2 rule d | A2 | Replay of the bundle |
| --- | --- | --- | --- |
| 1.5.6 | fail | fail | reproduced; ledger identical to the recorded one |
| 1.5.7 | fail | fail | reproduced |
| 1.6.5 | fail | fail | reproduced |
| 1.6.6 | pass | pass | not reproduced |
| 1.8.12 | pass | pass | not reproduced |
| 1.8.13 | pass | pass | not reproduced |
| 1.9.0 | pass | pass | not reproduced |
| 1.9.1 | pass | pass | not reproduced |
| 1.9.2 | pass | pass | not reproduced |

Every row is the same case run through the same checker. `src/earful/core/` contains no
reference to this issue.

## Reproduce

Requires [uv](https://docs.astral.sh/uv/).

```bash
scripts/make_env.sh 1.5.6 2026-04-30
.venvs/lk-1.5.6/bin/earful replay tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule --expect reproduced

scripts/make_env.sh 1.6.6 2026-07-20
.venvs/lk-1.6.6/bin/earful replay tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule --expect clean
```

`make_env.sh` installs the release with its dependencies resolved as of the given date
in UTC. Set `EARFUL_LOCK=write` to record the result in `compat/lk-<version>.lock.txt`. `earful replay` runs the case
three times and exits 0 when the outcome matches `--expect`. The first command prints
`breaks the rule       yes` and `the ledger recorded   yes`. The second prints
`breaks the rule       no`.

To print every verdict for the recorded run:

```bash
.venvs/lk-1.5.6/bin/earful check tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule/minimal.ledger.jsonl
```

## The case

`earful.livekit.cases:book_then_interrupt`, seed 0, default contract policy.

- **Agent.** One tool, `create_reservation`. It writes one reservation to the backend and
  returns `"Reservation <receipt> confirmed for 6 guests."`.
- **Scripted model.** If the context holds a tool result, it says "Your table is booked."
  Otherwise, if the user asked for a table, it says a 5.2 s acknowledgement and calls
  `create_reservation`.
- **User.** "Book a table for six tonight." from 0.5 s to 2.5 s. "Is the table by the
  window?" from 5.0 s to 6.0 s.
- **Backend.** Every write commits. The reservation is one intent with one authorized
  effect.
- **Session.** VAD endpointing, 0.5 s minimum interruption duration, 0.5 s minimum
  endpointing delay.

## What the ledger shows on 1.5.6

| Time (s) | `seq` | Event |
| --- | --- | --- |
| 2.700 | 13, 14 | Model call 1. The reply is the acknowledgement plus a `create_reservation` call |
| 3.000 | 19 to 22 | The tool is called, the backend commits reservation R1, the tool returns |
| 3.200 | 23 | The acknowledgement starts playing |
| 5.200 | 28, 29 | The first interim transcript of the second speech arrives. The framework pauses the output |
| 6.200 | 36, 38, 39 | The final transcript arrives. The framework clears the output, 2.0 s into the reply |
| 6.500 | 46 | Model call 2. Its context holds the first user turn, the interrupted reply and the second user turn. It holds no call item and no result for `call-1-1` |
| 6.800 | 50 to 53 | The model calls the tool again. The backend commits reservation R2 |
| 21.200 | 74 | The final chat history also holds nothing for `call-1-1` |

The checker reports:

- **M2 rule d**, for model call 2, model call 3 and the final history:
  `create_reservation (call-1-1) finished before this context, which holds 0 call item(s) and 0 result item(s) for it`
- **A2**: `2 durable effects for 'book-table-1'; the scenario authorized 1`

On 1.6.6 the context of model call 2 holds the call and its result
(`Reservation R1 confirmed for 6 guests.`). The model says "Your table is booked." and the
backend holds one reservation.

## Which part is the framework's

M2 rule d is the framework's behaviour. A tool returned, and the next model call was shown
neither the call nor its result.

A2 also depends on the model. The scripted model books again because it is shown no
result. A model that did not book again would leave one reservation, and M2 rule d would
still fail.

## How much timing room the failure has

The bundle on 1.5.6 records a failure for starts of the second speech from 3.000 s
to 8.310 s. In that range the speech interrupts the reply that made the tool call. The
first speech can start anywhere from 0 s to 2.5 s. Both ranges are in the bundle's
`manifest.json` under `windows`.

## On the real clock

The reduced case was also run on the real clock, with nothing patched, three times on
the release that has the defect and three times on the first release that passes
(`docs/testing.md`, section 10). 18 November 2026, macOS, Python 3.13.

```bash
.venvs/lk-1.5.6/bin/earful crosscheck tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule
.venvs/lk-1.6.6/bin/earful crosscheck tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule
```

| livekit-agents | Virtual clock | Real clock, 3 runs | Largest drift |
| --- | --- | --- | --- |
| 1.5.6 | breaks A2 and M2 rule d | 3 of 3 break A2 and M2 rule d and agree with the virtual run | 31.6, 34.1, 36.9 ms |
| 1.6.6 | breaks nothing | 3 of 3 break nothing and agree with the virtual run | 33.5, 32.8, 33.7 ms |

A real-clock run agrees when the same events happen in the same order, each within
100 ms of its virtual time, each segment plays the same words give or take one where it
was cut short, every model call is shown the same context, the same writes commit and the
same rules break. The second reservation is made on the real clock as it is on the
virtual one. A real-clock run is not repeatable, and none of these six is evidence on
its own.

## Evidence

- Bundle: `tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule/`.
  `minimal.case.json` is the case. `minimal.ledger.jsonl` is every event of the recorded
  run: the scripted user, the framework's own events, the sink and the backend.
  `manifest.json` holds the frozen rule, the windows and the environment it was made in.
- Recorded ledger hash on 1.5.6:
  `333cc1991db57d1055dc50b2c492e45610d6c1ef7d45dcf1d341419478d596b0`. A replay on 1.5.6
  gives this hash. CI checks that on Linux and macOS.
- Tests: `tests/test_historical_cases.py`, `tests/test_search_live.py`. CI runs both and
  replays the bundle on every supported LiveKit release.

## Limits

- The VAD, STT, LLM and TTS are scripted. The `AgentSession` is the real one, run in
  process on a virtual clock.
- "Played" means consumed by Earful's audio sink. The audio never leaves the process.
- The real-clock runs remove the virtual clock and nothing else. The providers, the sink
  and the backend are the same scripted ones.
- The case produces the behaviour the issue describes. It does not use the reporter's
  agent.
- The case runs on the eight supported releases. 1.6.6 is the first of them that passes.
