# A cough silences the reply to a tool call

[Live timeline](https://smartfox96.github.io/earful/pipecat-5823.html)

A caller asks for a table, then coughs while the reservation is in progress. The
backend commits the booking once. The caller never hears whether it succeeded.
A tool result can arrive while Pipecat is tracking user speech and leave the model
waiting for a new turn. [pipecat-ai/pipecat#5823](https://github.com/pipecat-ai/pipecat/issues/5823),
[pipecat-ai/pipecat#5960](https://github.com/pipecat-ai/pipecat/issues/5960).

## Result

| pipecat-ai | L1 milestone 3 | A2 | Replay of the bundle |
| --- | --- | --- | --- |
| 1.16.0 | fail | pass, one write | reproduced with the recorded ledger |
| 1.17.0 | fail | pass, one write | reproduced |
| 1.18.0 | fail | pass, one write | reproduced |

Removing the cough yields one committed reservation and one audible confirmation on
every release.

## Reproduce

Requires [uv](https://docs.astral.sh/uv/).

```bash
scripts/make_pipecat_env.sh 1.16.0
.venvs/pc-1.16.0/bin/earful replay tests/bundles/pc-1.16.0.cough_during_tool_call.L1-milestone-3 --expect reproduced
.venvs/pc-1.16.0/bin/python scripts/spike_5823.py

scripts/make_pipecat_env.sh 1.17.0
.venvs/pc-1.17.0/bin/earful replay tests/bundles/pc-1.16.0.cough_during_tool_call.L1-milestone-3 --expect reproduced
.venvs/pc-1.17.0/bin/python scripts/spike_5823.py

scripts/make_pipecat_env.sh 1.18.0
.venvs/pc-1.18.0/bin/earful replay tests/bundles/pc-1.16.0.cough_during_tool_call.L1-milestone-3 --expect reproduced
.venvs/pc-1.18.0/bin/python scripts/spike_5823.py
```

To print every verdict for the recorded run:

```bash
.venvs/pc-1.16.0/bin/earful check tests/bundles/pc-1.16.0.cough_during_tool_call.L1-milestone-3/minimal.ledger.jsonl
```

## The case

`earful.pipecat.cases:cough_during_tool_call`, seed 0, default contract policy.

- **Bot.** One advertised tool, `create_reservation`, writes one reservation.
- **Model.** It issues the tool call silently and says “Your table is booked” once
  it sees the tool result.
- **User.** Asks for a table from 0.5 s to 2.5 s, then coughs from 4.0 s to 4.4 s.
  The cough has an empty transcript and expects no reply.
- **Backend.** The write takes 3.0 s and commits once.

## What the ledger shows on 1.16.0

| Time (s) | `seq` | Event |
| --- | --- | --- |
| 3.300 | 8–9 | The model asks to book a table and produces no text |
| 3.600 | 11–12 | The tool calls the backend |
| 4.200 | 13–17 | Speech detection opens an empty turn and interrupts the tool |
| 4.600 | 18 | Speech detection ends |
| 6.600 | 19 | The reservation commits |
| 9.600 | 20 | The empty turn closes |
| 10.600 | 21–22 | The session ends without a second model request or any playout |

**L1 milestone 3** reports that the original turn produced no audible reply. **A2**
passes because exactly one reservation committed.

## Which part is the framework's

With `cancel_on_interruption=True`, Pipecat cancels the tool coroutine. The backend
write still commits, and the empty turn schedules no model request. With
`cancel_on_interruption=False`, the tool returns, but its result still fails to
trigger a second model request. The control reaches a second request and speaks its
confirmation.

## How much timing room the failure has

The committed bundle records a failing range for the cough's start from **3.100 s to
6.899 s**, with passes at the outer ends. Searching the original conversation tried
173 cases with 106 failures of L1 milestone 3. Changing backend latency gave failures
from 0.101 s to 30.590 s in that search.

## On the real clock

```bash
.venvs/pc-1.16.0/bin/earful crosscheck earful.pipecat.cases:cough_during_tool_call --runs 3
.venvs/pc-1.17.0/bin/earful crosscheck earful.pipecat.cases:cough_during_tool_call --runs 3
.venvs/pc-1.18.0/bin/earful crosscheck earful.pipecat.cases:cough_during_tool_call --runs 3
```

| pipecat-ai | Virtual clock | Real clock, 3 runs | Largest drift per run |
| --- | --- | --- | --- |
| 1.16.0 | breaks L1 milestone 3 | 3 of 3 agree | 20.5, 18.9, 19.3 ms |
| 1.17.0 | breaks L1 milestone 3 | 3 of 3 agree | 18.0, 18.8, 17.6 ms |
| 1.18.0 | breaks L1 milestone 3 | 3 of 3 agree | 15.9, 16.9, 18.5 ms |

The runs agreed on the same committed write, absence of speech, and broken rule.
The cross-check measures corresponding event times with a 100 ms tolerance.

## Evidence

- Bundle: `tests/bundles/pc-1.16.0.cough_during_tool_call.L1-milestone-3/`.
  Its `manifest.json` records the frozen predicate, timing windows and environment.
- Recorded ledger hash on 1.16.0:
  `7fc5a571b85352655ab1fa4cb49a1f833fe98446f0b433e14399e4a4a11294c0`.
- Tests: `tests/test_pipecat_historical_cases.py`. CI also runs the 20-run repeatability
  check and replays the bundle on every supported release.

## Limits

- Pipecat runs its real pipeline with scripted providers, a simulated audio sink, and
  a simulated reservation backend.
- Playout measures audio consumed by the sink. The scenario exercises the same lost
  reply described upstream using its own booking bot.
