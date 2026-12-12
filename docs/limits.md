# Limits

What Earful does not do and what it cannot see, in one place. Each entry names the page
that explains it.

## What is tested

A run is one conversation against a scripted user, a scripted model, a scripted voice and
a fake backend. A test shows a failure only in behaviour its script models: the
quickstart finds a double booking because its scripted model tries a failed call again.

Earful does not grade answers, prompts, recognition accuracy or voice quality, and it
does not record production calls ([`contracts.md`](contracts.md#1-what-a-contract-is)).

A failed contract is evidence about one run against what the test declared. Whether it is
a defect of the framework, of the application or of the test is decided by a person
([`contracts.md`](contracts.md#7-attributing-a-failure)).

## What is simulated

- **Providers.** The STT, the model, the voice and the VAD are Earful's scripted ones. No
  run says how a real provider behaves
  ([`compatibility.md`](compatibility.md#what-is-outside)).
- **Playout.** The output is a sink that consumes audio frames on the virtual clock and
  counts samples. It says nothing about a network, a client buffer or what a caller
  heard. With the standard sink the output stops the instant it is told to, so L2
  measures when the framework gives the command
  ([`contracts.md`](contracts.md#3-played-audio)).
- **The voice.** Each word's audio is as long as its letters times `seconds_per_letter`.
  A real voice drifts from the framework's estimate of what was spoken by other amounts,
  which is why M1's tolerance is declared and its measured drift is on every verdict
  ([`contracts.md`](contracts.md#m1-played-vs-remembered)). On LiveKit the scripted voice
  declares no markup, so livekit-agents leaves `expressive` off, and a scripted reply that
  contains markup tags is spoken as written.
- **Turns.** By default a turn ends on the scripted VAD's silence (or, in `entrypoint=`
  mode, a scripted turn detector or analyzer substituting for the application's own). A
  real turn-taking model's predictions are outside what a run tests. On LiveKit, a plugin
  turn detector the entrypoint builds, such as `MultilingualModel()` or `EnglishModel()`,
  is built without its downloaded model files and then replaced by the scripted one. A
  model the application runs through `JobContext.inference_executor` makes the run invalid.
  In direct `agent=` mode on LiveKit, Earful traces typed and untyped `AgentSession`
  constructors, local variables, and module functions or methods in the selected agent's
  module to report scope; use `Case(entrypoint=...)` to run unmodified `entrypoint(ctx)`
  code and LiveKit `RealtimeModel` sessions directly.
- **The backend, providers and lifecycle.** Backend writes can fail, time out or be lost;
  providers can inject STT interim/revision, LLM stall/cancellation/tool-only, TTS
  alignment/burst/stall/reconnect and early/late end-of-turn faults; and lifecycle faults
  can inject mid-speech hangups, duplicate client writes and session closes with a write
  pending (`fault_profile="providers"`, `"lifecycle"`, or `"all"`)
  ([`search.md`](search.md#7-limits)).

## What cannot be run

- Networked transports and live external providers (rooms, WebRTC media, real STT/LLM/TTS
  APIs). In `entrypoint=` mode, Earful supplies an in-memory `JobContext` / `Room` (LiveKit)
  or `VirtualTransport` (Pipecat) and substitutes providers — including LiveKit
  `RealtimeModel` and Pipecat `OpenAIRealtimeLLMService` — in place.
- Two speeches of the user that overlap. A case or a ledger that declares them is refused.
- On LiveKit in direct `agent=` mode: an `AgentSession` or `Agent` option outside the
  table in [`compatibility.md`](compatibility.md#the-options-earful-models-on-livekit),
  such as an agent with its own STT, VAD, model or voice, or a turn detector other than the
  framework's default on the VAD. A run refuses each in one line before it starts, and a
  run whose agent hands over to an agent that breaks the table is invalid.
- On Pipecat in direct `bot=` / `pipeline=` mode: a real service or transport, a
  `vad_analyzer`, a `VADProcessor`, a turn model, turn strategies other than the three
  [`pipecat.md`](pipecat.md#what-runs-and-what-does-not) names, context summarization, and
  frames queued from outside the pipeline (use `entrypoint=` to run unmodified
  `run_bot(transport, runner_args)` entrypoints with virtualized `VADProcessor`,
  `TurnAnalyzerUserTurnStopStrategy`, `OpenAIRealtimeLLMService`, and transport/RTVI
  handlers). A function the bot registers after `bot()` returns, and audio a processor
  plays of its own, make the run invalid. For entrypoints, construct the model service
  inside the entrypoint so Earful can observe its tool registrations.
- Audio repeated on its way to the output. A word that reaches the output with more audio
  than it was synthesized with makes the run invalid.
- `earful init` reads LiveKit agent classes, Pipecat bot factories and both frameworks'
  async entrypoints from module names or Python file paths. Agents with their own providers
  run through a generated entrypoint. Required factory arguments receive `None`.
  Entrypoints that use application metadata or startup HTTP may need those inputs in the test.

## The virtual clock

During a case, `asyncio.to_thread` runs inline. Synchronous IPv4 and IPv6 socket calls
that attempt network I/O are blocked and recorded as clock escapes. Declare application
HTTP routes or stand in for the service. Other work that leaves the clock, including
child processes, makes the run invalid. A case may explicitly allow daemon threads.

`datetime.datetime.now()`, `datetime.datetime.utcnow()` and `datetime.date.today()`
read virtual time in UTC (naive `now()` returns UTC so runs agree across host timezones).
UUIDs, `secrets`, `os.urandom`, no-arg `random.Random.seed`, and global `random` use the
run seed, with global `random` state saved and restored around the run. Direct-import
rebinding covers loaded application modules including `__main__`, but cannot reach a
function already captured in a closure, class attribute, or default argument before the run.
Synchronous sockets and external DNS lookups are blocked and recorded as clock escapes.
A blocking call such as `time.sleep` consumes wall time without advancing the virtual
clock. An existing thread becomes visible when it wakes the loop.

On Python 3.11 a Pipecat run uses `asyncio.wait_for` as Python 3.12 has it. A Pipecat bot
deployed on 3.11 uses the one from `wait_for2`, which pipecat-ai installs there, and tasks
due at one instant can run in another order than in the run
([`compatibility.md`](compatibility.md#what-ci-runs-for-pipecat)).

[`compatibility.md`](compatibility.md#the-virtual-clock) lists every read that is virtual
and every read that is not.

A run that deadlocks with nothing scheduled is ended after 60 real seconds. A run whose
code blocks the thread is not ended.

**Process reuse vs fresh processes.** A search reuses worker processes across bulk candidates
and confirms every reported failure, kept bundle and replay run in a fresh spawned process
when the scenario is importable (unless `EARFUL_WORKERS=0` or `workers=0` is set). Application
code that creates an `aiohttp.ClientSession` once at import binds it to the first run's event
loop and can fail subsequent runs in the same process; construct HTTP sessions inside the run
or entrypoint (or use LiveKit's `http_context.http_session()`). Application code that draws
entropy once at import and once per run through the same source only matches run-for-run in a
fresh process.

**Relative turn placement (`Turn` / `UserSpeech.after_reply`).** Three known limits apply when
placing turns relative to a prefix run:

- A filler reply (such as `"Let me check."`) before a tool call is not tied to the final
  answer, so a `barge_in` turn can anchor on the filler or a `gap` turn can anchor on the
  earliest/latest active event rather than a semantic reply boundary.
- Relative turns calibrate once against the baseline prefix run; delays or faults added later
  during search can shift reply onset relative to the resolved timestamps.
- A `barge_in` turn requires a reply playing at the end of the prefix (or starting after it)
  and refuses to silently clamp past the preceding speech's silence; use explicit
  `UserSpeech(start, end, ...)` timestamps when a scenario needs non-reply silence or exact
  timing.

## Tools and side effects

- A1, A2 and A3 see a write only if it reaches Earful's backend, through `effect` or a
  declared `Effect`. A tool that writes some other way leaves the three unobservable for
  its intent ([`contracts.md`](contracts.md#26-a-tool-that-leaves-nothing-in-the-backend)).
- A plain `Effect` replaces the tool body. Use `Effect(target=...)` to exercise the tool’s
  validation, errors and idempotency key through an async service stand-in. Use
  `Effect(run_body=True)` to write to the backend before executing a stateful tool.
- The scripted model's tool calls are checked by argument name. Argument values are not
  checked ([`testing.md`](testing.md#2-the-model)).
- On LiveKit a scripted reply keeps to what the request allows, such as no tool call under
  `tool_choice="none"`, and a run whose reply breaks it is invalid
  ([`compatibility.md`](compatibility.md#the-options-earful-models-on-livekit)). A rule
  cannot see the request's `tool_choice`: give the context of such a request a rule that
  answers without a call.
- On LiveKit, plain in-process `Toolset`s (such as `EndCallTool`) are witnessed, while
  `MCPToolset` and remote/dynamic `AsyncToolset`s are refused by name. Unwitnessed tools
  make the run invalid or unobservable.
- Unsupported runtime options and topologies are refused before running: on LiveKit,
  `turn_detection="manual"`, `mcp_servers`, `tool_handling`,
  `use_tts_aligned_transcript`, `ivr_detection`, `RunContext.update()`, non-default
  `on_duplicate`, and mid-run cascade <-> realtime mode switches; on Pipecat,
  `ExternalUserTurnStrategies`, `EagerUserTurnStopStrategy`,
  `ClassifierUserTurnStopStrategy`, `LLMSummarizeContextFrame`, unsupported LLM
  `settings.extensions`, custom `Pipeline` subclasses with internal workers, multiple
  realtime services or secondary LLMs/TTSs, and multi-worker `WorkerRunner` topologies.
- Context items rewritten or injected by application code without a matching
  `ContextPolicy` setting or `mark_context` / `context_op` mark are flagged as
  `undeclared-context-transform` by M1 and M2.

## What each contract cannot decide

A verdict that was not judged carries a code ([`contracts.md`](contracts.md#5-verdicts)).
With nothing to judge, such as a deadline after the run ended, it is not exercised, and it
fails an assertion only if the test names the contract in `require`. With evidence lost
it is unobservable, and it fails an assertion and a search unless `allow` names its
`CONTRACT/CODE`.

| Contract | Evidence lost when |
| --- | --- |
| [A1](contracts.md#a1-retired-intent) | The intent's tool was called after the retirement and nothing reached the backend for the intent (`outside-backend`), or HTTP write order could not be resolved against retirement (`http-write-order`) |
| [A2](contracts.md#a2-one-logical-effect) | A tool for the intent was called and nothing reached the backend for the intent (`outside-backend`), or application work remained running at the end (`work-pending`) |
| [A3](contracts.md#a3-truthful-confirmation) | The start of the claim's first word cannot be derived (`word-start-unknown`), or nothing reached the backend for the intent (`outside-backend`) |
| [M1](contracts.md#m1-played-vs-remembered) | The final history was read before the playout finished (`history-before-playout`), a handoff intervened under `handoff="inherit"` (`handoff-context`), uncorrelated assistant messages lacked `ContextPolicy` / `mark_context` (`undeclared-context-transform`), or declared redaction erased every distinguishing word (`redacted-reply`) |
| [M2](contracts.md#m2-turn-integrity) | For a tool call: the tool was not witnessed or ran without a call id. For its value: the result has no stable text form. Across handoffs or custom transforms: `handoff-context` or `undeclared-context-transform` |
| [L1](contracts.md#l1-progress) | A tool the model called was not witnessed, or a handoff context could not be matched back to the turn |
| [L2](contracts.md#l2-interruption) | Never. A speech with no reply under way or waiting to play has nothing to judge |

What the contracts leave alone:

- A2 does not judge too few effects.
- M2 does not judge whether a reply is in the context at all, or the order of tool calls
  among themselves.
- L1 uses the time budget the scenario declares. A tool that waits by design can receive
  an allowance in `L1.tool_wait_us`. The allowance applies only when that tool runs.
- Across a handoff between agents, M2 does not judge what the agent handed over to is
  told of the handoff itself: the application builds that agent's context. Declare
  `ContextPolicy(handoff="fresh_allowed")` if the receiving agent intentionally starts
  with a fresh context ([`contracts.md`](contracts.md#m2-turn-integrity)).
- Two events at the same instant have no order the scenario decides. A stop that reaches
  the sink as the audio ends, and a tool that returns as a call for a later turn is made,
  are held to neither order ([`contracts.md`](contracts.md#23-order-and-time)).
- Explicit lineage in `earful.ledger/2` resolves utterances and remembered messages
  directly without searching candidate readings; intentional transforms that strip lineage
  require `ContextPolicy` or `mark_context`
  ([`contracts.md`](contracts.md#25-utterance-lineage)).
- L2 computes the interruption point from the declared threshold. If a release counts
  speech another way, the point is wrong. The `reference_in_doubt` flag and the decision
  lag on every verdict are there to show it.
- When LiveKit runs parallel tool calls from one model response, it waits for the entire
  batch before committing `function_call` and `function_call_output` items into the chat
  context. While a sibling call in the batch is still running, M2 does not fault an earlier
  completed call in that batch for missing items on intermediate requests.
- In stock `pipecat-ai` (`1.16.0`, `1.17.0`, `1.18.0`), `FunctionCallCancelFrame` is a `SystemFrame`
  that jumps ahead of `FunctionCallInProgressFrame` (`ControlFrame`) when the user barges in
  before `LLMAssistantAggregator` processes the in-progress frame; the aggregator ignores
  the early cancel and leaves `"IN_PROGRESS"` (or an async-tool status message) in
  `LLMContext`, which M2 legitimately reports against the framework.

## The search

[`search.md`](search.md#7-limits) has the full list. In short:

- A standard candidate moves one time or adds one fault. `pairs` also tries selected
  combinations, including two times moved to boundaries.
- A time is put 10 ms and 2 ms before a transition, at it, and 2 ms and 10 ms after it.
  Standard searches try 10 ms before, at, and 10 ms after a pure word end.
  A failure needs at least one of the sampled values.
- The boundaries are read from one run. The search chooses where to look and does not
  prove that every ordering was tried.
- No delay is made longer than 10 s.
- The reduced case is 1-minimal. A smaller failing case may exist, and a reduction cannot
  reduce the scenario's code.
- A search that found nothing is read with its coverage list: what was reached, and what
  could not be judged.

## Bundles and replays

- A bundle names its scenario's code and does not contain it. A replay imports and runs
  that code, so replay only bundles you trust.
- The scenario digest covers one file, the module that defines the scenario's function.
  An agent in another module can change without a replay saying so.
- The files of a bundle are checked against its manifest, and nothing checks the manifest.
  A manifest whose rule no contract has, or whose recorded ledger does not break its rule,
  is refused.
- A replay gives the recorded ledger only on the release, the Earful version and the
  scenario code the bundle was made with
  ([`search.md`](search.md#6-the-bundle-earfulbundle1)).

## The real clock

A real-clock run is never evidence on its own. `cross_check` reads it against the virtual
run, within a declared tolerance. It takes as long as the conversation it scripts, and
other work on the machine shows as drift
([`testing.md`](testing.md#10-on-the-real-clock)).

## Releases and platforms

| | Tested |
| --- | --- |
| livekit-agents | 1.5.6, 1.5.7, 1.6.5, 1.6.6, 1.8.12, 1.8.13, 1.9.0, 1.9.1, 1.9.2 |
| pipecat-ai | 1.16.0, 1.17.0, 1.18.0 |
| Python | 3.10 to 3.14 with livekit-agents, 3.11 to 3.13 with pipecat-ai |
| Systems | Linux and macOS. Windows is not tested |

A release inside an extra's range that is not in the table is accepted with a warning.
A release outside the range is refused. Supported pipecat-ai series: 1.16, 1.17, 1.18. See the
release table ([`compatibility.md`](compatibility.md)).

A search of your own agent on a release that has one of the known defects can meet
it. [`compatibility.md`](compatibility.md#livekit-agents) says which releases have which.

## The report

The report draws one run. Its framework lane explains the run and decides no verdict.
The page is tested in Chromium only
([`report.md`](report.md#what-the-report-does-not-claim)).

A witnessed handoff may switch to a fresh agent context. M1 and M2 report `handoff-context` where ownership of earlier conversation is unknown. L1 still checks later turns.

## Known defects of Earful

Earful reports a wrong result in the situations below. Each one is in the repository as a
small application under `tests/shapes/`, or as a test, that is expected to fail until
Earful is right. A test holds this list to them.

### LiveKit applications

None.

### Pipecat applications

None.

### A scenario changed in a way that should not matter

Each of the five variations (`every time shifted`, `a declared delay longer`, `a starting
history`, `a reply voiced in two parts`, and `the same case run again`) leaves every
verdict unchanged across the shape corpus on both LiveKit and Pipecat.

### What every adapter should do

| Behaviour | LiveKit | Pipecat |
| --- | --- | --- |
| A write in flight at the end settles | Holds | Holds |
| An exception in application code is recorded | Holds | Holds |
| A closed session ends the run | Holds | Holds |
| A stuck pipeline hits the ceiling | Holds | Holds |
| `tool_choice` is honoured | Holds | Holds |
| Two runs give one ledger | Holds | Holds |
| The user is still heard after the active agent changes | Holds | Holds |
| A reply's voice and memory carry its id | Holds | Holds |

### Elsewhere

None.
