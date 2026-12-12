# Troubleshooting

This page is keyed on the message Earful prints. Each message is quoted as livekit-agents
1.9.2 or pipecat-ai 1.16.0 gives it, with the names of the quickstart's booking example.
Search the page for a few words of yours.

A message reaches you in one of three ways. The `earful` command prints a refusal as one
line that starts with `earful:` and exits 2. A test gets the same text as a `ValueError`.
A run that is not valid evidence raises `InvalidRun` in a test, and the command prints
each reason after `invalid:` and exits 3.

## Installing and importing

### The framework is not installed

```text
ImportError: earful.livekit needs livekit-agents, which is not installed. Install it with: pip install "earful[livekit]"
```

`pip install earful` installs the part that reads ledgers and nothing else. Install the
extra of the framework the agent uses: `earful[livekit]` or `earful[pipecat]`. On
Python 3.10 the `pipecat` extra installs Earful alone, since pipecat-ai needs 3.11.

From the command, a scenario whose module imports a framework that is not installed is
refused with the extra to install:

```text
earful: scenario 'test_booking:booking' could not be imported: it needs livekit-agents, which is not installed. Install it with: pip install "earful[livekit]"
```

### The framework release is outside the range

```text
ImportError: earful.livekit supports livekit-agents from 1.5.6 up to, and not including, 1.10, and 1.10.0 is installed. Install a supported release with: pip install "earful[livekit]"
```

The adapter refuses to import on a release its extra does not accept
([`compatibility.md`](compatibility.md)). Install a release in the range.

### The framework release is not tested

```text
UntestedRelease: Earful is not tested on livekit-agents 1.8.11. The tested releases are: 1.5.6, 1.5.7, 1.6.5, 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1, 1.9.2
```

A warning, given once when the adapter is imported. The release is in the range and no
test of Earful has run on it. Runs are still checked for validity. To silence it once the
suite passes on that release:

```python
import warnings

from earful import UntestedRelease

warnings.simplefilter("ignore", UntestedRelease)
```

## A scenario that is refused

Nothing has run when one of these is printed.

### The scenario's name

```text
earful: a scenario is named module:function, such as test_booking:booking; got 'test_booking'
```

```text
earful: no scenario 'test_booking:bookings': module 'test_booking' has no attribute 'bookings'
```

```text
earful: scenario 'test_booking:model' is not a function that takes no arguments and returns a Case: model is of type ScriptedModel
```

The command takes a scenario as `module:function`, where the function takes no arguments
and returns a `Case`. The module is imported from the directory the command runs in.

### The scenario's own code raises

```text
earful: scenario 'test_booking:booking' could not be built: TypeError: Case.__init__() got an unexpected keyword argument 'speechs'. Did you mean 'speeches'? (test_booking.py, line 41)
```

The module raised while it was imported, or the function raised while it built the case.
The file and the line are those of the scenario.

### The agent is an object

```text
earful: agent is called once for each run and returns the agent, so it is a class or a function; got an object of BookingAgent. Write agent=lambda: BookingAgent(...)
```

Each run needs a fresh agent, so `Case.agent` is what builds one.

### The case contradicts itself

```text
earful: the speeches at 0.5 s and 2.0 s overlap
```

```text
earful: the user hangs up at 1.0 s, before the speech at 0.5 s is over
```

```text
earful: unknown backend mode 'idempotent'; choose from ['plain', 'keyed']
```

```text
earful: L1: unknown policy values ['slack']; it defines ['max_steps', 'slack_us', 'tool_wait_us']
```

Each names what is wrong and what is accepted. A search does not build such cases: a
value that gives no case is skipped and counted as impossible.

### An effect names a tool the agent does not have

```text
unapplied  effect for 'create_booking' was declared and unused. The starting tools were ['create_reservation'].
```

A key of `Case.effects` has to be the name the model calls the tool by (either on the
starting agent or on an agent handed over to during the run). If the run finishes without
seeing that tool on the starting agent or in any call, the report lists it as `unapplied`
along with the starting tools. On Pipecat an empty list means `bot` registered no
function on the model service it was handed.

### A session or agent option Earful does not model

```text
earful: session_kwargs may not set 'min_endpointing_delay': use Case.min_endpointing_delay
```

```text
earful: session_kwargs 'mcp_servers' reaches an MCP server over the network
```

```text
earful: BookingAgent sets endpointing min_delay=0.8 and the case gives the session 0.5: set Case.min_endpointing_delay to the agent's value
```

LiveKit. A run takes only the options it models, and the run's header states them. Set
the option through the `Case` field the message names. An option that is refused with a
reason cannot be run: run the agent without it.
[`compatibility.md`](compatibility.md#the-options-earful-models-on-livekit) lists every
option and what Earful does with it.

### A rule or a contract that does not exist

```text
earful: no contract rule 'A3'. A rule is CONTRACT/RULE, one of: A1/rule, A1/in-flight, A2/rule, A3/rule, M1/rule 1, M1/rule 2, M1/rule 3, M1/rule 4, M1/rule 5, M2/rule a, M2/rule b, M2/rule c, M2/rule d, M2/rule e, M2/rule f, L1/milestone 3, L1/stalled, L2/rule a, L2/rule b; or evidence lost, CONTRACT/CODE, one of: A1/outside-backend, A1/http-write-order, A2/outside-backend, A2/work-pending, A3/outside-backend, A3/word-start-unknown, M1/handoff-context, M1/history-before-playout, M1/undeclared-context-transform, M1/redacted-reply, M2/no-stable-text, M2/tool-unwitnessed, M2/handoff-context, M2/undeclared-context-transform, L1/handoff-context, L1/tool-unwitnessed
```

```text
earful: no contract 'A9'. The contracts are: A1, A2, A3, M1, M2, L1, L2
```

`allow` and `--keep` take a rule, such as `A3/rule`, or a code of evidence lost, such as
`A2/outside-backend`. `require` takes a contract, such as `A3`.

### The scenario cannot be imported

```text
ValueError: to keep a failure as a bundle, the scenario has to be importable: define it as a function at the top level of a module and pass that function, or its module:function name. A Case object, a lambda and a function defined inside another can only run in the process that built them
```

A worker process and a saved bundle build the scenario again from its name. The same
text, starting `to search in worker processes`, is raised by `explore(case, workers=4)`
for a scenario built inline ([`testing.md`](testing.md#6-where-a-scenario-lives)).

### A run started from async code

```text
RuntimeError: an Earful run starts its own event loop and cannot be started from inside a running one: call it from a function that is not async
```

`run`, `explore`, `replay` and `cross_check` are plain functions. Call them from a test
that is not `async def`.

### Two runs at once on two threads

```text
RuntimeError: another Earful run is in progress on another thread: a process runs one case at a time, so give each thread a process of its own
```

The virtual clock and the `random` module belong to the process. A search runs its cases in
processes of its own; tests that run cases side by side need `pytest-xdist` or another
process pool.

### `effect` called outside a run

```text
RuntimeError: effect('book-table') was called outside an Earful run: there is no backend to write to
```

A stand-in service that calls `effect` works only inside a run. Code that uses the
stand-in elsewhere, such as a unit test of the tool alone, needs another stand-in.

## A run that is invalid

An invalid run finished and yields no verdict
([`ledger.md`](ledger.md#validity)). In a test:

```text
earful.scripted.case.InvalidRun: run is invalid: harness error: work left the virtual clock (threads started: 1)
```

`exc.reasons` lists the reasons and `exc.result` holds the run, with its ledger.

### The scripted model called a tool the agent does not offer

```text
invalid: harness error: call 1: the scripted model called 'create_reservatoin', which the agent does not offer; it offers ['create_reservation']
```

```text
invalid: harness error: call 1: the scripted model called 'create_reservation' with the arguments ['party']; the tool takes ['party_size'] and needs ['party_size']
```

The script is wrong. Correct the name or the arguments in the rule that makes the call.

### The scripted model called a tool where the request allowed none

```text
invalid: harness error: call 4: the request allowed no tool call (tool_choice='none'), and the scripted model called ['look_up_hours']. livekit-agents asks so once max_tool_steps rounds of tool calls have run, and while the session closes: script a reply without a call for that request
```

A real model answers such a request in words. Give the model a rule that answers without
a call once the tool has run, or raise `max_tool_steps` in `session_kwargs`. The session
is asked to close once the agent is quiet, so a request made while it closes comes from
code that runs as it closes, such as `on_exit`.

### The scripted model has no rule for a context

```text
invalid: harness error: policy raised on call 1: NoRule: no rule matches a context whose latest user message is 'A table for four tonight, please.' and which holds 0 tool result(s); rules: user_said('menu',). Add a rule for it, or otherwise()
```

The framework showed the model a context the script does not cover. Add a rule, or end
the model with `.otherwise(say=...)`. In a search this is expected of some cases: a moved
speech can lead to a context the script was not written for. Those cases are listed as
not judged.

Any other exception a policy raises is reported the same way, as
`policy raised on call 1: RuntimeError: ...`.

### A claim does not fit its reply

```text
invalid: harness error: call 1: claim Claim(intent='book-table', first_word=0, last_word=5) does not fit reply 'Booked.'
```

A claim's words are counted from 0 and `last_word` is included. The reply here has one
word.

```text
invalid: schema: event 27 (llm.response): claim names undeclared intent 'book-table'; the scenario has to list it among its intents
```

A claim names an intent of the case: one in `Case.intents`, or one an `Effect` declares.

### Work left the virtual clock

```text
invalid: harness error: work left the virtual clock (threads started: 1)
```

```text
invalid: 1 pieces of work left the virtual clock for a thread
```

Something in the agent's code, or in a tool, used a thread, a socket or a child process.
That work takes real time, which the virtual clock cannot move
([`compatibility.md`](compatibility.md#the-virtual-clock)). The second message identifies work submitted
to an explicit executor. Cases run `asyncio.to_thread` and the default executor inline. Give the agent a stand-in for the service
that does the work. Use the source location in the diagnostic to find the call.

A caught socket exception still appears in the run. For example, a telemetry exporter
can catch a name lookup of its collector that was blocked on the virtual clock:

```text
work left the virtual clock: name lookup of telemetry.example (HTTPS) blocked on the virtual clock (agent.py:42 in export)
  # For async HTTP, declare HttpRoute on Case and use an async client.
  effects={"tool": Effect("intent", target="myapp.services:Client.write")}
  # Pass the effect to Case, or disable the SDK's telemetry for this run.
```

Replace the effect's tool name, intent, and target with your own. For passive daemon
threads such as SDK telemetry, use `Case(..., allow_daemon_threads=True)`. The thread
diagnostic shows its name, target, and `daemon=True` or `daemon=False`. When the
loop watched a socket or file descriptor, use a service effect or an in-memory fake.
The diagnostic shows the socket endpoint when the OS supplies it.

### Work still running when the run stops waiting

```text
invalid: harness error: the agent was still busy 30 s after the scenario: the session is thinking or speaking; tool create_reservation is running
```

```text
invalid: harness error: the framework did not end within 30 s after the scenario
```

A run without a hangup waits, within `drain_timeout`, for the agent to fall quiet and then
for the framework to end. When the event loop is livelocked, these make the run invalid;
otherwise the run records `stalled` on `run.end` and fails `L1/stalled` so the stall is
reported as a progress failure rather than discarding the rest of the verdicts. The first
message names what was still running: a tool that never returns, a reply still generated
or played, a user turn the pipeline holds open. The second comes from a framework that
would not end once asked, such as a Pipecat processor that holds the `EndFrame`. A tool
that awaits an answer nothing gives, or a call to a service the scenario does not stand in
for, is the usual cause. Give the tool a stand-in, declare it an effect, or raise
`drain_timeout` if it is only slow.

### A tool whose calls cannot be recorded

A reason of this form names the tools:

```text
invalid: harness error: call 1: the model is offered ['look_up_hours'] without the witness
```

LiveKit. Earful records the function tools of the agent and of the session. A tool
inside a toolset is offered to the model with no record of its calls. A function tool
listed on the agent or on the session itself is recorded.

### A clock read that could not be made virtual

```text
invalid: harness error: __main__.Unbuilt.at reads the wall clock and could not be given the virtual one
```

A pydantic model has a field whose default is a clock read, and its validator could not
be rebuilt. The message names the model and the field
([`compatibility.md`](compatibility.md#the-virtual-clock)).

### A LiveKit member Earful does not model

```text
invalid: harness error: JobContext.session_directory is not modelled
invalid: harness error: InferenceExecutor.do_inference('lk_end_of_utterance_en') is not modelled
```

In `entrypoint=` mode the application runs on Earful's in-memory `JobContext` and `Room`.
Reading a member they do not model makes the run invalid and names the member. When the
error ends the entrypoint, the command refuses the run with the same message and exits 2.

A plugin turn detector built in the entrypoint, such as `MultilingualModel()`, holds the
job's inference executor and is replaced by the scripted turn detector, so it never runs.
`do_inference` is reached only by a model the application runs itself, which would take
real time outside the virtual clock. Stand in for that call in the test.

## A run that raises

An exception from the scenario's own code during a run fails a test as it is. The
command refuses it in one line, with the file and the line of the scenario, and exits 2:

```text
earful: scenario 'test_booking:booking' could not be run: RuntimeError: no database (agent.py, line 12)
```

An agent whose constructor raises is the common case. An exception that Earful itself
raised is not caught: the command prints the traceback, and that is a bug to report.

A run in which nothing is scheduled and nothing can happen is ended after 60 real seconds:

```text
VirtualTimeStall: virtual-time loop idle for 60 real seconds with nothing scheduled: the run is deadlocked (check the framework's error log)
```

Something awaits an event that no timer and no scripted provider will produce. A tool
that waits on a real service is the usual cause.

## A contract with no pass or fail

### Not exercised

```text
booking (seed 0, livekit-agents 1.9.0) has no pass or fail for the required A2

A2 was not exercised: the run has no write request for a declared intent
```

`require=["A2"]` asked for a verdict and the run held nothing for A2 to judge. A contract
is exercised when the run has:

| Contract | At least one |
| --- | --- |
| A1 | speech that retires an intent and whose transcript was delivered |
| A2 | write request for a declared intent |
| A3 | claim whose last word was played |
| M1 | reply or spoken text whose playout finished or was abandoned |
| M2 | model call |
| L1 | delivered speech that expects a reply |
| L2 | speech the VAD reported that is neither noise nor a backchannel |

For A2 and A3 the usual causes are a scripted model that never calls the tool, and a
tool whose write does not reach Earful's backend ([`testing.md`](testing.md#3-side-effects)).

### The run lost the evidence for a contract

```text
the run lost the evidence for A2/outside-backend
```

A verdict could not be judged because evidence it needs was lost, and the code after the
slash says which ([`contracts.md`](contracts.md#5-verdicts)). `outside-backend`: a tool
for an intent was called and nothing reached Earful's backend, so the tool writes some
other way; declare it an effect, or have it write through `effect`.
`undeclared-context-transform`: the application injected or rewrote context messages
without declaring a matching `ContextPolicy` or calling `mark_context` / `context_op`:

```text
item 1 is an uncorrelated user message ('Welcome back'); set ContextPolicy(allow_synthetic_turns=True) or mark it with earful.mark_context() if intentional
```

`tool-unwitnessed`: a tool the model called is not one Earful witnesses. When the loss is
expected, name it in `allow`, as a rule is named. A search reports each as a rule of its
own, with the change that caused it.

### A required contract had nothing to judge

```text
L2 had nothing to judge: no reply was under way, or waiting to play, while the user held the floor (no-reply-under-way)
```

The run never reached what the contract judges, so `require` fails. For L2, have the user
speak while a reply plays. For L1, `run-ended` means the deadline fell more than
`drain_timeout` after the scenario: a declared delay that long, or a voice that slow,
needs a larger `drain_timeout`.

### Unobservable

```text
unobservable (outside-backend · Tool wrote outside backend): a tool for the intent was called but nothing reached the backend
```

The tool ran and made no write through `effect`, so what it did cannot be known
([`contracts.md`](contracts.md#26-a-tool-that-leaves-nothing-in-the-backend)). Hand the
agent a stand-in that calls `effect`, or declare the tool an `Effect`. Each contract's
section in `contracts.md` has a row, Unobservable, that lists its other causes.

## A search

### The case cannot be run as written

```text
earful: the case as given cannot be searched: harness error: policy raised on call 1: NoRule: no rule matches a context whose latest user message is 'A table for four tonight, please.' and which holds 0 tool result(s); rules: user_said('menu',). Add a rule for it, or otherwise()
```

A search starts from one valid run of the scenario as written. Make `earful run` of it
valid first.

### No case could be judged

```text
booking on livekit-agents 1.9.0: 1 cases tried, 0 judged, 0 contract rule(s) broken
    ...

not judged: 1 of 1 cases, which leaves the search with no result
```

Every case the search tried was refused, raised or gave an invalid run. The lines that
follow give each reason with its count and an example. The assertion fails and the
command exits 3, since such a search shows nothing about the contracts.

```text
no case was tried, which leaves the search with no result
```

The search was asked for nothing it could move: no variable, no fault, or speeches and
moments the case does not reach. Widen it.

### A run made to find where to put things could not be judged

```text
not read: 1 run(s) made to find where to put things could not be judged, so the cases they would place were not tried; the search fails
    the case as given, without speech 1: invalid: harness error: policy raised on call 1: NoRule: ...
```

Before it moves a speech, a search runs the case without that speech, and before it
moves the hangup, the case without the hangup. It also runs the case under each fault,
and with each delay stretched. The cases each such run would place are made from its
ledger, so when the run is invalid or raises, none of them is tried, and the search
fails. Most often the scripted model has no rule for the context the run reaches: give
it one, or an `otherwise()`. To leave a speech out, pass `speeches=` with the others; to
leave a fault out, pass `faults=` without it.

A search with some cases not judged and others judged passes, unless one of them raised:

```text
booking on livekit-agents 1.9.0: 60 cases tried, 58 judged, 0 contract rule(s) broken
    ...

not judged: 2 of 60 cases; the search fails, since 2 raised
    2 error: RuntimeError: boom
        such as backend.timeout 1, commit first
```

A case that raises is an error in the scenario's code or in Earful
([`search.md`](search.md#2-the-same-failure-a-predicate)).

### The budget ran out

```text
incomplete: the budget of 20 runs was spent with 586 case(s) not run. Nothing is concluded about them
```

`max_runs` stopped the search. Raise it, or narrow the search with fewer variables
([`search.md`](search.md#3-the-boundary-scheduler), How many runs).

### An unknown variable or fault

```text
earful: unknown variables ['speech.start']; choose from ['speech.position', 'speech.end', 'speech.stt_delay', 'llm.ttft', 'llm.duration', 'tts.ttfb', 'backend.latency', 'user.hangup']
```

```text
earful: unknown faults ['backend.slow']; choose from ['backend.error', 'backend.timeout', 'backend.drop', 'backend.stall', 'backend.applied_then_error', 'stt.trailing_interim', 'stt.revise', 'llm.stall', 'llm.cancelled_stream', 'llm.tool_only', 'tts.drop_word_events', 'tts.burst', 'tts.stall', 'tts.reconnect_delay', 'http.connection_reset', 'http.connection_aborted', 'http.connection_refused', 'turn.early_eou', 'turn.late_eou', 'user.mid_speech_hangup', 'client.duplicate_write', 'session.close_with_write_pending']
```

### Nothing was kept

```text
earful: --keep needs --out, the directory to write bundles to
```

```text
not kept, since no case broke them: L2/rule b
```

```text
ValueError: the search found no case that breaks L2/rule b
```

A bundle is written for a rule the search found broken. The second line is the command's
and the third is what `keep` raises.

```text
not kept A2/rule: the reduced case gave the ledger that broke A2/rule in 1 of the 3 runs made after the reduction; a case that does not repeat is not kept as a bundle
```

The search found the rule broken, and the reduced case did not break it in every run made
after the reduction. `earful search` prints what it found first, and its exit status is
the search's. Look for a time read off the virtual clock in the scenario's code
([`limits.md`](limits.md#the-virtual-clock)).

### The test `earful init` wrote fails on A2

`earful init` ends its output with:

```text
           its search fails (A2) while a write has no idempotency key declared;
           the file says where to declare one
```

The generated model calls the tool again after a failure, and no tool body runs, so the
second call writes twice, which is the failure the test exists to find. If the tool sends an
idempotency key its service honours, declare both in the file: `Effect(..., key=...)`
for the tool and `backend_mode="keyed"` on the case.

## Worker processes

```text
earful.scripted.api.WorkersUnavailable: a worker process died before any had run a case. A worker is a fresh interpreter that imports this process's main module, so a script that searches with workers must do so under `if __name__ == "__main__":`, and cannot be run from standard input or an interactive session. workers=0 runs the search in this process
```

Put the search under the guard, or pass `workers=0`. Under pytest and from the `earful`
command nothing is needed.

A sandbox or a container that may not start processes gives:

```text
earful.scripted.api.WorkersUnavailable: worker processes cannot be started here (PermissionError: [Errno 13] Permission denied). workers=0 runs the search in this process
```

`earful search` then searches in its own process and says so, unless `--workers N` was
given. The pytest fixture searches in the test's process unless a number was given.

A case that ends the worker running it gives:

```text
earful.scripted.api.WorkersUnavailable: a worker process died after the workers had run 1 cases. Something in the case it was running ended the process: memory ran out, or native code crashed. workers=0 runs the search in this process, where that case can be seen
```

```text
earful: EARFUL_WORKERS is a number of processes, 0 for none; got 'many'
```

```text
ERROR: --earful-workers takes a number of processes or auto; got many
```

The environment variable takes a number. The pytest option takes a number or `auto`.

## Bundles and replays

### A bundle that is not there or was changed

```text
earful: cannot read failures/lk-1.9.0.booking.A2-rule/manifest.json: No such file or directory
```

```text
earful: failures/lk-1.9.0.booking.A2-rule/minimal.case.json is not the case the manifest records: its digest is 2e3c54615c7f10dc20f6cfa748dd46a989bfeb5f2ae91ccf86f1a9e27dcb27ef, and the manifest has b57976836c39e4b8c46be18020c285424bee074930feb2974dbb76d09390b7c5
```

Every file of a bundle is checked against its manifest before anything runs
([`search.md`](search.md#6-the-bundle-earfulbundle1), Reading). A file that was edited is
refused. Keep the failure again to change it.

### The replay says the scenario changed

```text
  scenario code changed yes
```

The module that defines the scenario's function differs from when the bundle was kept.
Any edit to that file shows here, a comment included. The replay's other lines still
describe the code as it is now.

### The replay is neither reproduced nor clean

```text
  breaks the rule       not judged
  A2 gave               not_exercised
  other rules broken    L2/rule b
```

`earful replay` exits 3, whatever `--expect` says, when a run was not valid evidence,
when the rule's contract had nothing to judge or could not judge in a run, or when the
runs differ. Read the `invalid:` lines it prints and the contract's outcome. A contract
with nothing to judge means the reduced case no longer reaches what the rule is about:
the scenario's code changed, or the release behaves another way before that point. A
test of a fix asserts `clean`, which needs a pass in every run and every kept delay and
fault applied. An `unapplied` line names one the runs never reached: the fix changed what
the case exercises, and the replay cannot show it is gone.

### A bundle that does not show the failure it names

```text
earful: failures/lk-1.9.0.booking.A2-rule/minimal.ledger.jsonl does not break A2/rule under earful.contracts/3: the bundle does not show the failure it names
```

The recorded ledger of the reduced case does not break the rule the manifest names. The
manifest was edited, or the bundle was kept under an earlier version of the contracts
whose rule judged that ledger otherwise; the message then names both versions. Keep the
failure again with this Earful.

## `earful init`

```text
earful: test_booking_agent.py is already there; move it, or name another file with -o
```

```text
earful: agent:Reservations is not a class of agent (a subclass of livekit.agents.Agent), a LiveKit AgentServer/WorkerOptions, or an async entrypoint. `earful init` accepts `module:Class`, `module:function` or `path/to/file.py:name`
```

```text
earful: CannotBeBuilt() raised RuntimeError: no configuration. `earful init` builds the agent to read its tools
```

`earful init` builds the agent to read its tools, with `None` for each argument its
constructor requires. A constructor that raises needs suitable setup in your test.
For an application that builds its own agent, pass its async entrypoint to `earful init`.
Use `path/to/my-agent.py:entrypoint` when the filename contains a hyphen.

```text
earful: `earful init` cannot write a call of the tool 'redeem': it has no value for the argument 'voucher.code' that the tool accepts (String should match pattern '^[A-Z]{3}-[0-9]{4}$')
```

The scripted call needs a value for each required argument, and none it knows fits this
one. Write the test by hand from [`testing.md`](testing.md).

```text
earful: needs_a_service(llm, reservations=None) raised AttributeError: 'NoneType' object has no attribute 'connect'. `earful init` calls the bot to read the functions it registers
```

Pipecat. `earful init` calls the bot function with a model service of its own and `None`
for each argument after it, to see what it registers. Give it a function that registers
the bot's functions without using those arguments, or one that takes only the model
service.

## A Pipecat pipeline that is refused

```text
ValueError: TurnAnalyzerUserTurnStopStrategy, Pipecat's default, runs a turn model on the user's audio, and Earful sends none: give UserTurnStrategies stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=...)]. use Case(entrypoint=...) to virtualize providers in place
```

```text
ValueError: the pipeline has to hold ends.output once, at its top level: Earful scripts and witnesses the run there. In order: ends.input, ends.stt, a user context aggregator, ends.llm, ends.tts, ends.output. use Case(entrypoint=...) to virtualize providers in place
```

A case's own pipeline is checked before the run starts. If a direct LiveKit agent or
Pipecat bot supplies its own providers or transport, use `Case(entrypoint=...)`.
[`pipecat.md`](pipecat.md#what-runs-and-what-does-not) lists what a direct pipeline can hold.

## Where the evidence is

A test that fails with the `earful` fixture writes the ledger and an HTML report of each
run under `.earful/`, in a directory named after the test, and its failure output ends
with the paths ([`testing.md`](testing.md#8-with-pytest)). From the command,
`earful run SCENARIO --ledger FILE` writes the ledger of a run, valid or not, and
`earful report FILE -o report.html` draws it.

## HTTP requests, cassettes and entrypoint setup

```text
unmatched HTTP request GET https://bistro.example/health (agent.py:42 in check_health)
  # Pass this route to Case. Use an intent for a durable write.
  http=[HttpRoute("*", "https://bistro.example/*", response={})]
  # For a non-HTTP helper, pass effects={"tool": Effect("intent", target="myapp.services:Client.write")} to Case.
```

Use the read-only route for telemetry or reads. For a write, use its method and full
path, with the case's intent. For example:

```python
from earful import HttpRoute

http = [HttpRoute("POST", "https://bistro.example/book", intent="book-table", response={"ok": True})]
```

```console
synchronous httpx.Client cannot run on the virtual clock (GET https://bistro.example/health) (agent.py:42 in check_health)
  # use httpx.AsyncClient and await the request, then pass this route to Case.
  http=[HttpRoute("*", "https://bistro.example/*", response={})]
  # For a blocking tool write, pass effects={"tool": Effect("intent")} to Case.
```

Use an async client in the tested code. When the tool uses an async helper around
the blocking call, `Effect(target=...)` can stand in for that helper. For a tool
that only performs the write, `Effect("intent")` replaces its body.

```console
WebSocket upgrade to https://bistro.example/stream is not answered by HttpRoute (agent.py:42 in connect_stream)
  # HttpRoute serves HTTP/1.1 request-response pairs, not WebSocket streams.
  # Stand in for the WebSocket client helper with effects={"tool": Effect("intent", target="myapp.services:Client.write")},
  # or inject an in-memory fake for the streaming dependency.
```

```console
aiohttp proxy http://proxy.example:8080 for https://bistro.example/health; Earful answers target hosts directly without an HTTP proxy (agent.py:42 in check_health)
  # Remove explicit proxy configuration and declare HttpRoute for the target host:
  http=[HttpRoute("*", "https://api.example/*", response={})]
  # Or stand in for the service helper with effects={"tool": Effect("intent", target="myapp.services:Client.write")}.
```

Host `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY` environment variables
are cleared for the duration of a virtual run and restored on exit. Remove explicit
`proxy=` or `mounts=` client configuration during tests, and replace WebSocket stream
helpers with an `Effect` or in-memory fake.

```text
cassette 'booking.cassette.json' has no recorded reply for context with latest user turn 'Please book it.' and 1 tool result(s); supply fallback=... or run earful record
```

Try recording that conversation again or add a policy that handles this context.
Searches can reach contexts containing provider or tool errors that a successful
recording never saw. Set the provider API key before using `earful record`.

```text
cassette 'booking.cassette.json' does not exist; run earful record first
```

Check the path and record the cassette before replay. A fallback serves new contexts
after the cassette has loaded.

```text
recording needs an API key; set OPENAI_API_KEY or pass api_key
chat completion HTTP 401: invalid API key
```

The CLI reads `OPENAI_API_KEY`. A programmatic recording may supply `api_key=`
or use a `completer=` callable. An HTTP error includes the provider's message when
it supplies one. Check that the key is valid for the configured endpoint.

```text
pass either agent or entrypoint, not both
pass either bot or entrypoint, not both
entrypoint returned without calling AgentSession.start()
entrypoint returned without calling PipelineRunner.run() or WorkerRunner.run()
entrypoint did not register a PipelineTask or PipelineWorker with runner
```

Choose one application factory or entrypoint. The LiveKit entrypoint must reach
`AgentSession.start()`. The Pipecat entrypoint must run a pipeline task or
register a pipeline worker with its runner. Check early returns, configuration
branches and the setup function your case imports.

```text
prewarm requires Case(entrypoint=...)
entrypoint pipeline contains a second LLMService (OpenAILLMService); Earful scripts one LLMService per pipeline
```

Supply the worker initializer alongside its LiveKit entrypoint. For a Pipecat
cascade, use one model service and one speech synthesis service in the pipeline.

```console
synchronous socket connect to 127.0.0.1:8080 blocked on the virtual clock (agent.py:42 in call_service)
```

Use an async HTTP client with a declared `HttpRoute`, or supply an in-memory
implementation of the service. Catching the socket exception still leaves the
attempt in the run diagnostics. A case runs `asyncio.to_thread` on the clock
thread, so moving a synchronous request into that call encounters the same guard.

## Missing, damaged or unfinished evidence

```text
event 15 (effect.requested): write for undeclared intent 'book-table'; the scenario has to list it among its intents
```

Name the write with an `Intent`, a tool-bound `Effect`, or the `intent` of an
`HttpRoute`. For a tool that can bypass the declared write, also name the tool on
the intent so the checker can report `outside-backend`.

```text
3 audio samples reached the sink altered
playout ran ahead of its audio 2 times
the run was on the real clock
```

Check whether a processor changed the stamped test audio or a sink consumed audio
before receiving it. These diagnostics protect the word and playout evidence.
A real-clock control can be compared with a virtual run using `cross_check`.

```text
declared but never applied: http.connection_reset 2: the fault was never injected
the scripted input did not complete within 32 s
backend write 1 had no outcome 30 s after the scenario
```

Check the request ordinals in the ledger when a declared fault went unused.
For an input deadline, check what held up input delivery or framework start.
For a pending write, check its delay and whether the run had enough drain time
to observe the outcome.

## LiveKit runtime option and close errors

```text
session_kwargs 'custom' is not an AgentSession option Earful models on livekit-agents 1.9.2; it passes ['max_tool_steps']
session.update_options(turn_detection='manual'): Earful scripts the VAD, and runs only the framework's default on it (None or 'vad')
tool 'book' awaited session.aclose(), which interrupts speech and deadlocks waiting for the tool itself to finish; call session.shutdown() instead
```

Use a modeled session option, keep the scripted VAD's supported detection
mode, and call `session.shutdown()` when a tool needs to end the session.
LiveKit entrypoints also refuse `mcp_servers`, `MCPToolset` / remote `AsyncToolset`,
`tool_handling`, `use_tts_aligned_transcript`, `ivr_detection`,
`RunContext.update()`, non-default `on_duplicate`, and mid-run cascade <-> realtime mode
switches before running.

## Pipecat dynamic tools, strategies and topologies

```text
the bot registered 'book' after bot() returned, so the run's header does not list it; dynamically registered handlers cannot be tested
bot() registered 'book' ahead of a different handler advertised by the pipeline; Pipecat would call the bot's handler in its place
LLMSummarizeContextFrame uses its own summary model, which Earful cannot script
effects must name the function that writes; a catch-all effect '*' is ambiguous
the bot attaches the LLM extension CustomExtension, which can change what the model's replies say on their way out; Earful scripts the model
```

Register handlers in the `bot(llm)` factory before returning, or run an
entrypoint for applications that update tools during a conversation. Keep one
handler per advertised name. Use the scripted model for summarization and
test models that transform replies separately. Declare catch-all handlers'
effects under the specific function names that write. Pipecat entrypoints also
refuse `ExternalUserTurnStrategies`, `EagerUserTurnStopStrategy`,
`ClassifierUserTurnStopStrategy`, custom `Pipeline` subclasses with internal
workers, multiple realtime services or secondary LLMs/TTSs, and multi-worker
`WorkerRunner` instances.
