# Writing a test

For a Pipecat pipeline, see [Writing a Pipecat scenario](pipecat.md).

A test gives Earful a scenario, runs it against a real `AgentSession` on the virtual
clock, and asserts the seven contracts (`docs/contracts.md`). This page covers the parts
of a scenario, the calls a test makes, the `earful` command and the pytest fixture.
`docs/search.md` covers what a search does and what a saved failure holds.

[`api.md`](api.md) lists every name and option with its signature.
[`troubleshooting.md`](troubleshooting.md) is keyed on the messages a test or the command
prints. [`limits.md`](limits.md) says what a test cannot show, and
[`glossary.md`](glossary.md) defines the terms used here.

Everything a test of a LiveKit agent needs is imported from `earful.livekit`. What needs
no framework (checking a recorded ledger, the `effect` call of a stand-in service) is
imported from `earful`.

```python
import livekit.agents as lk

from earful.livekit import Case, Effect, ScriptedModel, UserSpeech, explore, run
from earful.livekit import tool_returned, tool_succeeded, user_ever_said

from myapp.agent import BookingAgent  # the agent as the application ships it

model = (
    ScriptedModel()
    .when(tool_succeeded(), say="Your table is booked.", claims=["book-table"])
    .when(tool_returned(), say="Sorry, I could not make that booking.")
    .when(
        user_ever_said("table"),
        say="One moment.",
        call=("create_reservation", {"party_size": 6}),
    )
    .otherwise(say="How can I help?")
)

speeches = [UserSpeech(start=0.5, end=2.5, transcript="Book a table for six tonight.")]

case = Case(
    name="booking",
    agent=BookingAgent,
    effects={"create_reservation": Effect("book-table")},
    speeches=speeches,
    policy=model,
)


def test_a_booking_is_made_once_and_confirmed_truthfully():
    run(case).assert_contracts()        # the scenario as written
    explore(case).assert_contracts()    # every timing and fault near it
```

## 1. The scenario

A `Case` holds everything that defines a run. The same case and seed give the same
ledger.

Give `Case` either `agent` (a class or factory returning an `Agent`) or `entrypoint` (your
unmodified async `entrypoint(ctx)` function or `"module:entrypoint"`). With `agent`,
Earful builds the LiveKit session with separate scripted providers and silence-based turn
detection. With `entrypoint`, Earful runs your application's own entry function inside an
in-memory `JobContext` and `Room`, substituting STT, LLM, TTS, VAD, turn detectors and
`RealtimeModel` speech-to-speech sessions in place. Each result states what was run and
substituted.

| Field | What it is |
| --- | --- |
| `name` | Names the case in the ledger and in messages |
| `agent` | Builds the agent under test. Takes no arguments: an agent class, or a function that constructs one. Called once for each run. Mutually exclusive with `entrypoint` |
| `entrypoint` | Unmodified async `entrypoint(ctx)` function or `module:function` reference. Runs your real room/session wiring in memory, including realtime speech-to-speech (`RealtimeModel`). Mutually exclusive with `agent` |
| `speeches` | The scripted user: each `UserSpeech` has a `start` and an `end` in seconds from the first audio frame, and the `transcript` the scripted STT delivers. `backchannel`, `expects_reply` and `retires` say what the turn is (`docs/contracts.md`, section 4) |
| `policy` | The scripted model: a function from the context the framework presents to a `Reply` |
| `effects` | Tools that stand for one durable write, by tool name (section 3) |
| `intents` | Logical actions and how many durable effects each may have. Needed for an intent no declared effect names, or to authorize more than one effect |
| `hangup` | When the user hangs up, in seconds. The session is then closed |
| `delays`, `faults` | Provider delays, backend faults and provider faults declared as data. A search adds and moves these itself |
| `contracts` | Policy values for the contracts, where the defaults do not fit |
| `context_policy` | Declared intentional context transformations (`ContextPolicy`) for M1 and M2 |

The remaining fields set the scripted voice, the VAD and the session's turn handling.
The `Case` class lists them with their defaults.

A tool that deliberately waits can declare its completion allowance in microseconds.
For a three-second availability lookup, pass
`contracts={"L1": {"tool_wait_us": {"look_up_availability": 3_000_000}}}` to `Case`.
The allowance starts at the tool's finish check and applies only in a round that called it.

Write `speeches=[Turn("Hello."), UserSpeech.after_reply("What happens next?")]`
to let the agent finish each reply. Both forms accept `gap=`, `duration=` and
`barge_in=`. For example, `Turn("Wait.", barge_in=0.4)` starts 0.4 seconds into
the reply. For an opening interruption the agent must speak first. If a later turn
gets no spoken reply, Earful waits for the previous activity to settle.

During `earful record`, Earful runs each prefix with the live recording policy to
measure its playout. The recording reuses replies to contexts it has already seen.
Replay and search can use the saved cassette offline.

## 2. The model

The model is scripted. A reply depends only on the context the framework shows the
model, so the same context gets the same reply in every run, and a reply changes only
when the framework presents something different. The memory contracts measure what
the framework presents.

`ScriptedModel` writes the model as ordered rules. The first rule whose condition holds
gives the reply. `otherwise` gives the reply when none does. A context that no rule
matches is an error in the scenario and makes the run invalid.

So does a call the script got wrong. Each tool call of a reply is checked against the
tools the framework offers the model for that call: a name none of them has, an argument
the tool does not take, or a missing argument it needs makes the run invalid, and the
reason says what was expected:

```
invalid: harness error: call 1: the scripted model called 'create_reservatoin', which the agent does not offer; it offers ['create_reservation']
invalid: harness error: call 1: the scripted model called 'create_reservation' with the arguments ['party']; the tool takes ['party_size'] and needs ['party_size']
```

Argument names are checked and their values are not. On Pipecat the names are checked
for a function whose parameters the context declares (`docs/pipecat.md`), and a function
registered by name alone takes whatever the script gives it.

| Condition | Holds when |
| --- | --- |
| `user_said("stop")` | The latest user message contains the phrase, in any case |
| `user_ever_said("table")` | Some user message in the context contains it |
| `tool_returned("name")` | The context holds a result of that tool, a success or an error |
| `tool_succeeded("name")` | It holds a result of that tool that is not an error |
| `tool_failed("name")` | It holds results of that tool and all are errors |

The tool name can be left out to mean any tool. Conditions combine with `&`, `|` and
`~`. Any function from a `Context` to a bool is a condition: `Context` gives
`user_turns`, `last_user_turn`, `assistant_turns` and `tool_results` as typed values.

```python
from earful.livekit import tool_failed

retried_once = tool_failed("create_reservation") & (lambda c: len(c.tool_results) == 1)
```

A reply is given by its parts:

| Argument | Meaning |
| --- | --- |
| `say` | The text the model generates |
| `call` | A tool call: a tool name, a name with its arguments as a dict, or a list of these |
| `claims` | Intents the text tells the user succeeded. Contract A3 checks each against the backend |
| `ttft`, `duration` | The model's time to first token and total generation time, in seconds |

A policy can also be a plain function. It receives the context as a list of item
summaries and returns a `Reply`:

```python
from earful.livekit import Claim, Reply, ToolCall

def policy(items: list[dict]) -> Reply:
    if any(item["type"] == "function_call_output" for item in items):
        return Reply(text="Your table is booked.", claims=(Claim("book-table"),))
    book = ToolCall("create_reservation", '{"party_size": 6}')
    return Reply(text="One moment.", tool_calls=(book,))
```

## 3. Side effects

Contracts A1 to A3 are about durable effects, such as a booking. Earful
records them in its own backend, separately from what any tool returns, and a search
makes that backend slow, failing or lossy. The agent's writes have to reach it. There are
two ways, and neither changes how the agent is constructed.

**The agent is handed the service it writes to.** Give it a stand-in whose method calls
`effect` where the real service would make the write durable. The tool's own code runs:
its arguments, its error handling and its return value are the application's.

```python
from earful import effect
from earful.livekit import Intent

class FakeReservations:
    async def create(self, party_size: int) -> str:
        return await effect("book-table", {"party_size": party_size})

case = Case(
    name="booking",
    agent=lambda: BookingAgent(FakeReservations()),
    intents=[Intent("book-table", tools=("create_reservation",))],
    speeches=speeches,
    policy=model,
)
```

`effect` returns a receipt. It raises `BackendError` if the scenario declares that the
backend rejects the write, and `BackendTimeout` if it declares that the caller stops
waiting. Outside a run it raises `RuntimeError`.

**The tool talks to its service itself.** Declare the tool as an effect. In a run, a call
of the tool makes one write in place of the tool's body. Nothing in the agent changes.

```python
case = Case(
    name="booking",
    agent=BookingAgent,
    effects={
        "create_reservation": Effect(
            "book-table",
            key=lambda args: f"table-for-{args['party_size']}",
            result=lambda receipt, args: f"Reservation {receipt} confirmed.",
        )
    },
    speeches=speeches,
    policy=model,
)
```

| `Effect` argument | Meaning | Default |
| --- | --- | --- |
| `intent` | The logical action the write is for | required |
| `payload` | What is written, from the call's arguments | the arguments |
| `key` | The idempotency key: a string, or a function of the arguments | no key |
| `result` | What the tool returns, from the receipt and the arguments | the receipt |
| `latency` | How long the backend takes to commit, in seconds | 0 |
| `target` | Async service callable (`"module:qualname"` or `(owner, "attr")`) stood in for while the real tool body runs | `None` (replaces tool body) |
| `run_body` | If `True`, makes the backend write before executing the real tool body | `False` |

The same declaration can sit on the tool, for a team that wants it beside the code.
Outside a run the decorated tool is the tool as written:

```python
from earful.livekit import effect_tool

class BookingAgent(lk.Agent):
    @lk.function_tool
    @effect_tool("book-table")
    async def create_reservation(self, party_size: int) -> str: ...
```

A scenario's declaration for a tool is used over the tool's own. An effect declared for a
tool that was never seen during the run is reported in `unapplied` on `run.end` (so
handoff-stage tools can be declared upfront). The ledger header lists declared effects in
`effects`, recording `"replaces_body": false` (and `"target"` when set) whenever the real
tool body runs.

A write commits at its own time whatever happens to the tool that asked for it, so the
ledger shows a tool that was cancelled or timed out and a write that committed anyway.

## 4. One run

`run(case)` runs the scenario once and returns the result. `result.report` holds the
verdicts, `result.events` the ledger, and `result.assert_contracts()` raises
`ContractFailure`, an `AssertionError`, if a rule broke:

```
inline_booking (seed 0, livekit-agents 1.9.1) breaks A3/rule (Uncommitted confirmation)

A1  not_exercised  Retired intent
A2  pass           One logical effect
A3  fail           Truthful confirmation
    fail: {"reply": 2, "intent": "book-table-1", "words": [0, 3]} the user heard that 'book-table-1' succeeded before the backend recorded it
        rule (Uncommitted confirmation): the claim was heard at 9780000 us; the first effect for 'book-table-1' was never committed
M1  pass           Played vs. remembered
    pass: {"reply": 2} 4 of 4 words played; remembered 4
        flags: judged_on_final_history
M2  pass           Turn integrity
L1  pass           Progress
L2  pass           Interruption
```

`assert_contracts(allow=["L2/rule b"])` lets a named rule break, for a known defect of a
release under test. A rule is named by its contract and by what the report calls it:

| Contract | Rules |
| --- | --- |
| A1 | `A1/rule`, `A1/in-flight` |
| A2 | `A2/rule` |
| A3 | `A3/rule` |
| M1 | `M1/rule 1`, `M1/rule 2`, `M1/rule 3`, `M1/rule 4`, `M1/rule 5` |
| M2 | `M2/rule a`, `M2/rule b`, `M2/rule c`, `M2/rule d`, `M2/rule e`, `M2/rule f` |
| L1 | `L1/milestone 3`, `L1/stalled` |
| L2 | `L2/rule a`, `L2/rule b` |

A failed contract fails the assertion, and so does evidence lost: a verdict that is
`unobservable` because, say, a tool wrote outside Earful's backend fails it as
`A2/outside-backend` unless `allow` names that. A contract that is `not_exercised` had
nothing to judge and does not fail, so a run in which the model never calls the booking
tool writes nothing, leaves A2 not exercised and passes. `require` names the contracts a
test is about. Each must end with a pass or a fail:

```python
result = run(case)
result.assert_contracts(require=["A2", "A3"])
```

```
booking (seed 0, livekit-agents 1.9.1) has no pass or fail for the required A2

A2 was not exercised: the run has no write request for a declared intent
```

The verdicts follow, as above. A rule in `allow` or a contract in `require` that does not
exist raises `ValueError`, which lists those that do. A run that is not valid evidence
raises `InvalidRun` and yields no verdicts (`docs/ledger.md`, Validity).

## 5. A search

Use `earful search --quick` or `explore(..., preset="quick")` for a short search over
exact boundaries and single faults. For differential search, `earful diff --random N`
adds seeded samples and `--workers N` runs candidates in parallel.

`explore(case)` moves each time the scenario controls to just before, at and just after
every moment the system changes state, and adds each backend fault to each write
(`docs/search.md`, section 3). `assert_contracts()` on the result raises if any run
broke a rule, and says what was changed to reach the failure and how wide it is:

```
inline_booking on livekit-agents 1.9.1: 1145 cases tried, 1145 judged, 2 contract rule(s) broken
Earful built the session with scripted speech recognition, model replies, speech synthesis and silence-based turn detection. Application entry code was not run.
    1196 run(s): 6 to find where to put things, 1141 for the cases, 48 to measure the failures, 1 to read an example of each
    by contract: pass, fail, nothing to judge, evidence lost
    A1      0     0  1145     0  Retired intent
    A2   1132     0    13     0  One logical effect
    A3    906   117   122     0  Truthful confirmation
    M1   1141     2     2     0  Played vs. remembered
    M2   1145     0     0     0  Turn integrity
    L1   1127     0    18     0  Progress
    L2      0     0  1145     0  Interruption

A3/rule  in 117 case(s)  — Uncommitted confirmation
    the claim was heard at 9780000 us; the first effect for 'book-table-1' was never committed
    changed: backend.error 1
    also by changing: backend.drop 1; backend.drop 1 + backend.wait 1; backend.timeout 1, commit first + backend.latency 1
    breaks with backend.wait 1 under backend.drop 1 from 0.000 s (no case exists beyond it) to 30.000 s (still breaks where the search stopped)
    breaks with backend.latency 1 under backend.timeout 1, commit first from 6.781 s (passes beyond it) to 36.782 s (still breaks where the search stopped)

M1/rule 2  in 2 case(s)  — Heard speech missing from memory
    commit 1: 13 word(s) were played but only 11 are remembered: 1140000 us of played audio is forgotten
    final history: 13 word(s) were played but only 11 are remembered: 1140000 us of played audio is forgotten
    changed: user.hangup 0 at 6.740 s (not declared as written)
    breaks with user.hangup 0 from 6.740 s (passes beyond it) to 6.932 s (passes beyond it)
```

A rule that breaks only where two events fall on the same microsecond is reported and
not counted (`docs/search.md`, section 4). A rule the case breaks as written counts,
whether or not a case the search tried breaks it.

Cases that could not be judged are listed after the rules, grouped by reason, each with
its count and an example. A case whose run raised an exception fails the assertion: that
is an error in the scenario's code or in Earful, and the part of the search it stood for
was not looked at. Cases that were refused, or whose runs were not valid evidence, are
listed and do not fail it, unless none of the cases tried could be judged: such a search
shows nothing about the contracts.

On a search, `require` is asked of the case as written: the run the search starts from
must give each named contract a pass or a fail. The cases a search tries are not held to
it. A fault can remove what a contract judges, as a rejected write leaves no confirmation
for A3 to check.

`found.breaks()` gives each broken rule with an example case, as data. `run(case,
data=example)` runs that example again.

The options narrow or widen a search: `variables` (which times to move), `faults` or
`fault_profile` (`"backend"`, `"providers"`, `"lifecycle"`, or `"all"`), `speeches`,
`moments`, `words`, `pairs`, `profiles`, `expect` (custom temporal expectations), and
`metamorphic=True` (zero-config metamorphic checks). `docs/search.md`, section 3, says what
each does, and how a search reports the number of cases it is about to run.
The default search above is 1145 cases.

## 6. Where a scenario lives

A scenario is given in one of three forms.

| Form | Worker processes | Can be saved as a bundle |
| --- | --- | --- |
| A `Case` object | No | No |
| A function that returns a `Case`, defined in a test or as a lambda | No | No |
| A function at the top level of a module, passed as the function or as `"module:function"` | Yes | Yes |

`explore` without `workers` gives a scenario that can be imported one worker process per
processor, and runs the other forms in the process that calls it. A worker process and a
saved bundle both build the scenario again from its name, so both need a scenario that
can be imported. `explore(case, workers=4)` and `keep(...)` refuse one that cannot, before
anything runs, and say what to change. A search also checks what it is asked for
(the case, the variables, the faults) before it starts a worker, and raises
`WorkersUnavailable` where worker processes cannot be started at all.

`explore(scenario, workers=N)` runs the cases in N worker processes, and `workers=0` in the
process that calls it. A parallel search distributes the 1145 cases of section 5 across
workers. Those workers are started for the search and stopped when it ends, so each search runs the
scenario's code as it is at that moment. Each worker is a fresh interpreter that imports
the main module of the process that started it, so a script that searches with workers
needs the `if __name__ == "__main__":` guard. Where workers cannot be started, a search that
names no number runs in the process that calls it. Under pytest nothing is needed
(section 8).

Passed as a function, a scenario is built anew for each run. Passed as a `Case`, it is
copied for each run: its agent is built by its own factory each time, and its policy is
one object for all runs. A `ScriptedModel` cannot be changed and carries nothing between
calls. A policy function that keeps state of its own needs the function form.

## 7. Keeping a failure

After `explore(..., expect=[...])`, use `keep(found, "expect/<name>", directory)` for
a declarative expectation. For a relation that failed, use
`earful search SCENARIO --metamorphic --keep METAMORPHIC/<relation> --out DIR`.
The bundle contains the baseline and the reduced variant needed to replay the comparison.

Run the capture below on livekit-agents 1.5.6, where this booking breaks A2.

```python
from earful.livekit import explore, keep, replay

from earful.livekit.cases import book_then_interrupt

found = explore(book_then_interrupt)                # a top-level function
kept = keep(found, "A2/rule", "failures/double-booking")
again = replay("failures/double-booking")
assert again.reproduced and again.identical
```

`keep` reduces a case that breaks the rule to the smallest that still does, runs it three
more times, and writes it as a bundle if every run gives the ledger that broke the rule
(`docs/search.md`, section 6). A failure that does not repeat raises `ValueError` and
nothing is written.

`replay` checks every file of the bundle, then runs the reduced case again on whatever
release is installed. `reproduced` says that every run broke the rule, and `identical`
that the ledger is the one recorded. Once the defect is fixed, the bundle is the
regression test:

```python
from earful.livekit import replay


def test_the_double_booking_stays_fixed():
    assert replay("failures/double-booking").clean
```

`clean` says that every run was judged and the rule's contract passed in each. Assert
`clean`, and never `not reproduced`: a replay whose runs were not valid evidence, or in
which the contract had nothing to judge, is not reproduced either, and it is not clean.
For a saved rule, `judged` means every replay gave its contract a pass or a fail.
For a saved loss, each run can also answer by observing that loss.

`scenario_changed` says whether the module that defines the scenario's function differs
from when the bundle was kept. It covers that one file. An agent or a service stand-in
imported from another module is outside it (`docs/search.md`, section 6).

## 8. With pytest

Installing Earful registers a pytest plugin. Its `earful` fixture has the same `run`,
`explore`, `keep` and `replay`, and keeps the evidence of a test that fails:

```python
def test_a_booking_is_made_once_and_confirmed_truthfully(earful):
    earful.run(case).assert_contracts()
    earful.explore(case).assert_contracts()
```

When the test fails, the ledger of each run it made, and an example case with its ledger
for each rule a search of its found broken, are written under `.earful/`, in a directory
named after the test. Each ledger has a report beside it, one HTML page to open in a
browser (`docs/report.md`). The failure output ends with a section that says where:

```
---------------------------------- earful ----------------------------------
run 1 (booking) breaks A3/rule (Uncommitted confirmation)
    ledger  .earful/test_booking.py-test_with_a_failed_write/run-1.booking.ledger.jsonl
    report  .earful/test_booking.py-test_with_a_failed_write/run-1.booking.html
search 1 (booking) breaks A3/rule (Uncommitted confirmation): backend.error 1
    case    .earful/test_booking.py-test_searched/search-1.booking.A3-rule.case.json
    ledger  .earful/test_booking.py-test_searched/search-1.booking.A3-rule.ledger.jsonl
    report  .earful/test_booking.py-test_searched/search-1.booking.A3-rule.html
```

A test's directory is cleared when the test starts, so it holds the evidence of its last
run and nothing older. A test that passes writes nothing, and leaves no directory.
`.earful/` belongs in `.gitignore`.

| Option | Meaning |
| --- | --- |
| `--earful-out DIR` | Where the evidence goes. Default `.earful`, under pytest's root directory |
| `--earful-preset PRESET` | Default preset for fixture searches, `standard`, `quick` or `thorough` |
| `--earful-workers N` | Worker processes for a search that does not name a number; 0 runs it in the test's process. Default `auto` |

With `auto`, `earful.explore` gives a search one worker process per processor if its
scenario can be imported (section 6), and runs it in the test's process otherwise. Three
things keep a search in the test's process under `auto`: a scenario built inline, a test
run that pytest-xdist has already spread over the processors, and a machine where worker
processes cannot be started. A number, on the command line or in the call, is always taken
as given.

`EARFUL_WORKERS=N` in the environment gives `auto`, and `earful search`, a number to use
in place of one per processor. Set it where several test runs share a machine, since each
otherwise starts a worker for every processor. `EARFUL_WORKERS=0` keeps every search in its own process.

`earful.keep(found, "A3/rule")` without a directory writes the bundle under the test's
evidence directory.

In CI the evidence is worth keeping, since the machine that ran the test is gone when the
job ends. On GitHub Actions, two steps upload it when a test fails:

```yaml
      - run: pytest
      - uses: actions/upload-artifact@v4
        if: failure()
        with:
          name: earful-evidence
          path: .earful/
          include-hidden-files: true
          if-no-files-found: ignore
```

`include-hidden-files` is needed: the action leaves out a directory whose name starts
with a dot, and without it the upload is empty. The artifact holds each failing test's
ledgers, cases and reports. A report is one self-contained HTML page, so it opens
straight from the downloaded archive.

## 9. From the command line

```bash
earful init myapp.agent:BookingAgent
earful run myapp.scenarios:booking --ledger booking.ledger.jsonl
earful check booking.ledger.jsonl
earful search myapp.scenarios:booking --keep A3/rule --out failures
earful replay failures/lk-1.9.1.booking.A3-rule --expect reproduced
earful report failures/lk-1.9.1.booking.A3-rule -o report.html
```

| Command | Does |
| --- | --- |
| `earful init AGENT` | Writes a first conversation test requiring L1. Pass a class, factory or async entrypoint as `module:name` or `path/to/file.py:name`. Setup lists the tools it can see. Declare durable writes by name with `--write TOOL` (repeatable) to generate a write and retry test requiring A2, A3 and L1. Required constructor or bot arguments receive `None`; setup refuses a factory that cannot run this way. Use `-o FILE` to choose the destination. |
| `earful check LEDGER...` | Prints the verdicts for recorded ledgers. `--measures` adds what each verdict measured, `--json` prints one report per line |
| `earful run SCENARIO` | Runs a scenario once and prints its verdicts. `--case FILE` runs a saved case, `--ledger FILE` writes the ledger |
| `earful record SCENARIO` | Runs a scenario against an OpenAI-compatible Chat Completions endpoint (`--model`, `--base-url`, `--api-key` or `OPENAI_API_KEY`) and saves an `earful.cassette/1` file (`-o FILE`) for offline replay with `RecordedModel` |
| `earful search SCENARIO` | Searches a scenario, in one worker process per processor unless `--workers` says otherwise. Where worker processes cannot be started, as in some sandboxes and containers, it says so and searches in its own process; with `--workers N` given it refuses. `--keep CONTRACT/RULE --out DIR` writes a bundle for a rule that broke, in a directory of `DIR` named after the framework release, the scenario's function and the rule: `lk-1.8.12.booking.A3-rule` on livekit-agents, `pc-1.16.0.booking.A3-rule` on pipecat-ai. `--variables`, `--faults`, `--fault-profile` (`backend`, `providers`, `lifecycle`, `all`), `--metamorphic`, `--pairs`, `--profiles`, `--no-words` and `--no-windows` narrow or widen the search. It prints how many cases it is about to run on standard error, and `--max-runs N` stops it after N runs: a search cut short is incomplete and exits 3 unless a rule broke. With `--no-windows` a rule that breaks only at single instants counts as broken, and the output names the rules that were not measured |
| `earful replay BUNDLE_DIR` | Checks every file of a bundle against its manifest, then runs its reduced case again. `--expect reproduced` exits 0 if every run broke the rule, `--expect clean` if its contract passed in every run, and 1 otherwise. A replay with a run that was not valid evidence or gave the contract no pass or fail, or with runs that differ, exits 3 whatever is expected. `--repeats N` sets the number of runs |
| `earful crosscheck SCENARIO` or `BUNDLE_DIR` | Runs a case once on the virtual clock and `--runs` times on the real clock, and says whether the real-clock runs agree with the virtual one (section 10). `--tolerance-ms` and `--words` set how far they may differ, `--out DIR` writes every run's ledger |
| `earful diff SCENARIO SCENARIO_B` | Compares two scenarios, two recorded ledgers (`LEDGER_A LEDGER_B`), or one scenario across two Python environments (`--env-a PYTHON --env-b PYTHON`), searching for behavioral divergence on `--aspects` (`effects`, `spoken`, `liveness`, `verdicts`, `memory`) and shrinking the first difference |
| `earful report LEDGER` or `BUNDLE_DIR` | With `-o FILE.html`, draws the run as one HTML page: a timeline, the verdicts and every event (`docs/report.md`). Without it, writes the same out as text. `--format` names one or the other |

A scenario is named `module:function` on the command line, so it has to be importable
from where the command runs. `check` and `report` read files and work without the
framework installed. `--allow CONTRACT/RULE` on `check`, `run` and `search` lets a named
rule break. `--require CONTRACT` on the same three asks for a pass or a fail of that
contract, of each ledger, of the run, or of the case a search starts from. Both are
checked before anything runs.

| Exit status | Meaning |
| --- | --- |
| 0 | Nothing broke, or the replay did what `--expect` names. For `report`: the report was written |
| 1 | A contract rule broke, the replay did not do what `--expect` names, or a real-clock run did not agree with the virtual one |
| 2 | The command could not be carried out: bad arguments, a file that is not what it should be, a bundle with a file that is not what its manifest records, a scenario that does not exist, cannot be imported, built or run, or contradicts itself |
| 3 | No verdict: evidence was lost without its code being allowed, a run was not valid evidence, did not repeat, or could not be compared, a required contract got no pass or fail, a case of a search raised, a search could judge none of the cases it tried, or its budget of runs cut it short |
| 4 | An internal error in Earful; the command prints the traceback on standard error |

A rule that broke outranks a run without a verdict.

A refusal is one line on standard error, and it says what was expected. An exception
from the scenario's own code, while its module is imported or its function builds the
case, is refused the same way, with the file and the line that raised it:

```
earful: a scenario is named module:function, such as test_booking:booking; got 'test_booking'
earful: scenario 'test_booking:model' is not a function that takes no arguments and returns a Case: model is of type ScriptedModel
earful: scenario 'test_booking:booking' could not be built: TypeError: Case.__init__() got an unexpected keyword argument 'speechs'. Did you mean 'speeches'? (test_booking.py, line 41)
earful: agent is called once for each run and returns the agent, so it is a class or a function; got an object of BookingAgent. Write agent=lambda: BookingAgent(...)
earful: unknown backend mode 'idempotent'; choose from ['plain', 'keyed']
```

An exception from the scenario's own code once a run has started, such as an agent whose
constructor raises, is refused the same way:

```
earful: scenario 'test_booking:booking' could not be run: RuntimeError: no database (agent.py, line 12)
```

An error in Earful itself is shown whole, as a traceback.

## 10. On the real clock

Every run above is on a virtual clock: time moves only when the harness moves it, which
is what makes a run repeat. A production system has no such clock, so a finding is worth
one more check before it is reported. `cross_check` runs the same case on the real clock,
with nothing patched, and compares each of those runs with the virtual one.

```python
from earful.livekit import cross_check
from earful.livekit.cases import book_then_interrupt

checked = cross_check(book_then_interrupt, runs=3)
print("\n".join(checked.lines()))
```

```
book_then_interrupt on livekit-agents 1.5.6
on the virtual clock it breaks A2/rule, M2/rule d
3 of 3 real-clock runs agree with the virtual run, within 100 ms and 1 word(s)
run 1: agrees; breaks A2/rule, M2/rule d; largest drift 19.4 ms
run 2: agrees; breaks A2/rule, M2/rule d; largest drift 19.4 ms
run 3: agrees; breaks A2/rule, M2/rule d; largest drift 42.9 ms
```

A real-clock run agrees with the virtual run if it matches on six things.

| Aspect | What has to match |
| --- | --- |
| order | The same events happened. Two events further apart on the virtual clock than the time tolerance came in the same order |
| timing | Each event, from the user's first audio on, is within the time tolerance of its virtual time |
| audible | Each segment said the same text and was or was not cut short. A segment cut short played the same number of words, give or take the word tolerance |
| memory | Each model call was shown the same items, and the final history holds the same. A reply that was cut short may be remembered shorter or longer by the word tolerance |
| effects | The same writes were requested, with the same outcome each |
| verdicts | The same contract rules broke |

The tolerances are declared: `Tolerance(time_us=100_000, words=1)` by default. Session
start-up is left out of the timing, since it takes no virtual time and as long as the
machine takes.

A real-clock run takes as long as the conversation it scripts, and it is never evidence
on its own: `validity` marks every one invalid and `check` gives it no verdicts. The
cross-check reads it only against the virtual run. A real-clock run that is incomplete
for another reason, such as playout that ran ahead of its audio, cannot be compared, and
the result says so.

Run cross-checks on a machine that is doing nothing else. Other work delays the event
loop, and the delay shows as drift.

## 11. Entrypoints, realtime, custom expectations and diffs

- **Unmodified entrypoints and realtime speech-to-speech.** Pass `entrypoint=my_entrypoint`
  (or `"myapp.worker:entrypoint"`) to `Case` instead of `agent` to test your real
  `entrypoint(ctx)` function with an in-memory `JobContext` and `Room` (`room_name`,
  `job_metadata`, `participant_identity`, `participant_attributes`). Earful substitutes
  STT, LLM, TTS, VAD, turn detectors and LiveKit `RealtimeModel` sessions in place,
  records truncations as `realtime.truncated`, and checks truncation accuracy under M1.
- **Intentional context transformations.** If your agent keeps a sliding window, redacts
  PII, compacts tool outputs, injects synthetic turns, or starts fresh on handoff, declare
  a `ContextPolicy` on `Case` (or wrap edits with `mark_context` / `context_op`) so M1 and
  M2 accept those transforms instead of flagging `undeclared-context-transform`:

```python
from earful.livekit import ContextPolicy

windowed = Case(
    name="booking-windowed",
    agent=BookingAgent,
    effects={"create_reservation": Effect("book-table")},
    speeches=speeches,
    policy=model,
    context_policy=ContextPolicy(window="sliding", min_kept_turns=2),
)
windowed.check()
```

- **Custom temporal expectations (`expect`).** Add domain rules over ledger traces and
  pass them to `check(events, expect=[...])` or `explore(case, expect=[...])`. Failed
  expectations appear as `expect/<name>` and are searched and minimized alongside built-in
  contracts:

```python
from earful import check, expect

confirmed = expect(
    "booking-committed",
    expect.eventually(expect.effect_committed("book-table")),
)
check(result.events, expect=[confirmed]).assert_contracts()
```

- **Provider faults, lifecycle faults, voice pacing, and metamorphic checks.** Pass
  `fault_profile="providers"`, `"lifecycle"`, or `"all"` to `explore` (or `--fault-profile
  providers` / `--fault-profile lifecycle` / `--fault-profile all` to `earful search`) to
  inject STT interim/revision, LLM stall/cancellation/tool-only, TTS
  alignment/burst/stall/reconnect, early/late end-of-turn, mid-speech hangup, duplicate
  write, and close-with-write-pending faults. Tune scripted voice pacing with
  `tts_synthesis_rate` on `Case` (default `2.0`). Call `metamorphic(case)` (or pass
  `metamorphic=True` / `--metamorphic`) to check sub-threshold `noise-invariance` and keyed
  `retry-idempotency` without writing custom oracles.
- **Differential search (`diff`, `earful diff`).** Compare two implementations with
  `diff(old_scenario, new_scenario, aspects=("effects", "verdicts"))`, compare two ledgers
  with `earful diff a.ledger.jsonl b.ledger.jsonl`, or test a framework upgrade across two
  virtual environments with `earful diff myapp.scenarios:booking --env-a old/bin/python --env-b new/bin/python`.

### Running an existing application with HTTP

Point `entrypoint` at the function your worker calls. For example, if `bot.py`
exports `run_bot(ctx)`, pass `entrypoint="bot:run_bot"` to the case. This runs the
application's setup and keeps the tool bodies intact. Use an `agent` factory when
the test should build the session from just the agent.

```python
from earful.livekit import Case, HttpRoute

http_booking = Case(
    name="http-booking",
    entrypoint="bot:run_bot",
    speeches=speeches,
    policy=model,
    backend_mode="keyed",
    http=[
        HttpRoute("GET", "/health", response={"ready": True}),
        HttpRoute("POST", "https://bistro.example/bookings/{room}",
                  intent="book-table", tools=("create_reservation",), status=201),
    ],
)
```

Earful is the server: `aiohttp`, `httpx` and `httpx2` run whole, and their connections
reach a server on the run's clock that answers with the first matching HTTP route. The
client's own timeouts, cookies, redirects, retries and connection pool all run. A request
no route matches gets a 404 and makes the run invalid. A proxy, HTTP/2 and Unix sockets
are not served. HTTP writes enter the same backend as `effect()`. With `backend_mode="keyed"`, a repeated `Idempotency-Key` returns the existing receipt
once a write commits. An idempotent HTTP method (`GET`, `HEAD`, `PUT`, `DELETE`,
`OPTIONS` or `TRACE`) with an intent is keyed by its route's key, or else by its method,
normalized URL (scheme, host, path and query string) and body, and two applications of one
key are one effect in either mode.

A fault on an HTTP route is something a server does:

| Fault | On an HTTP route |
| --- | --- |
| `backend.latency` | the write is applied at its scheduled time; the answer comes after the latency |
| `backend.error` | the write is not applied; the server answers with the route's error status |
| `backend.stall` | the server reads the request and never answers; the write is not applied, or applied at read when the fault says `applied=True` |
| `backend.drop` with a time | the server reads the request, does not apply the write, and closes the connection without an answer after that time |
| `http.connection_reset` without a time | the server closes the connection before it reads the request. The request still counts as received for A2 when its route names an intent: nothing was applied |
| `http.connection_reset` with a time | the server reads the request, applies the write at read, and closes the connection without an answer after that time |
| `backend.applied_then_error` | the write is applied and the server answers with the route's error status |
| `http.connection_refused` | the connection attempt fails at the seam with the client's own connect error |
| `http.connection_aborted` with a time | the server reads the request, applies the write at read, and the connection ends with a reset instead of an end of file |
| `backend.timeout` | backend.timeout is refused on an HTTP route: a timeout is the client's. Declare `backend.stall` when the application has its own timeout and you want it to fire; `http.connection_reset` with a time for 'the write is applied and the caller is told of a failure' |
| `client.duplicate_write` | client.duplicate_write is refused on an HTTP route: it is a client's act, and the client library's own retry is the real one |
| `session.close_with_write_pending` | unchanged: the session is asked to close while the write is under way |

A timeout is the client's: under `backend.stall` each client's own timer fires, in its own
error class, at its own time. The client library's own retry is a request like any other,
and the request after a close of the same method, URL and body in the same instant carries
`retry_of`. `backend.*` faults count the backend's writes, shared with `effect()`;
`http.connection_reset` and `http.connection_aborted` count the requests the server
accepts a connection for, whether or not it reads them; `http.connection_refused` counts
connection attempts. To search for these faults, add
`explore(http_booking, fault_profile="all", random=60)`.

Declare `Intent("book-table", tools=("create_reservation",))` when a tool can
bypass the declared write and its name is absent from the route or effect.
This associates observed calls of the tool with the intent, so a bypass can
produce `outside-backend` evidence in place of an unexercised intent. A route that
names both its intent and its tools makes that association automatically.

Read `result.events` directly to check requests and writes in a failing run.
For example, select records whose `kind` is `http.requested`, then compare their
tool ordinals with `effect.requested` and `effect.committed`.

**Process isolation during search, keep and replay.** During a search, worker processes are
reused across candidates for speed. Before a search reports a failure on an importable
scenario, Earful confirms the failing case in a fresh spawned process so that cross-run
process state (such as a module-level `aiohttp.ClientSession` bound to an earlier event loop
or per-process entropy drawn at import) does not produce a false failure. Kept bundles
(`keep`, `--keep`) and replays (`replay`) likewise confirm each run in a fresh spawned
process unless `EARFUL_WORKERS=0` (or `workers=0` on `explore`) is set.

### Recording and replaying model replies

Use `earful record SCENARIO` to record one conversation with the live model and then run it offline with a
`RecordedModel` policy.

```sh
earful record myapp.scenarios:booking -o booking.cassette.json
```

Set `OPENAI_API_KEY` when recording. The recorder sends model contexts and tool
schemas to the configured Chat Completions endpoint. The cassette stores the context
and replies as readable JSON. Review these before sharing a cassette.

```python
from earful import RecordedModel

http_booking.policy = RecordedModel(
    "booking.cassette.json",
    fallback=model,
    claims={"book-table": ("booked your table",)},
)
```

A changed receipt number can reuse a recorded reply. Supply a rule-based fallback
that handles new contexts such as a tool error after an injected timeout. Claim
phrases tag the words that the checker uses to time an audible confirmation.
Use `earful search myapp.scenarios:booking --random 60` after setting the scenario's
policy to the recorded model.

### LiveKit greetings, handoffs and custom sinks

For an agent that speaks first, put its greeting in `Agent.on_enter()`. Call
`self.session.say("Welcome.")` for a literal greeting or
`self.session.generate_reply(instructions="Greet the caller.")` to exercise the
model. For a greeting-only case, use an empty speech list and a policy that can
answer before a user message appears.

When a tool returns another agent, keep the needed chat context on the receiving
agent. Loss of history at the boundary can produce `M1/handoff-context`. If the
handoff deliberately starts a fresh conversation, declare
`ContextPolicy(handoff="fresh_allowed")`.

To exercise output behavior, subclass `ClockedSink` and pass the class as
`Case(sink=YourSink)`. Set `sink_can_pause=False` for a nonpausable output.
Keep the inherited audio and playout reporting when changing how the sink
schedules an operation, so the ledger can still establish which words played.
