# API reference

Every public name of `earful`, `earful.livekit` and `earful.pipecat`, the `earful` command
and the pytest plugin. [Writing a test](testing.md) and
[Writing a Pipecat scenario](pipecat.md) show them in use. A signature below is written
without its type annotations. Times are in seconds unless a name ends in `_us`.

## Names

`earful` needs no framework. `earful.livekit` needs livekit-agents and `earful.pipecat`
needs pipecat-ai. A test imports from the adapter of the framework its agent uses.

| Name | `earful` | `earful.livekit` | `earful.pipecat` |
| --- | --- | --- | --- |
| `AspectDiff` | yes | | |
| `BackendError` | yes | yes | yes |
| `BackendTimeout` | yes | yes | yes |
| `Bundle` | yes | yes | yes |
| `Case` | | yes | yes |
| `CaseRefused` | yes | yes | yes |
| `CassetteRecorder` | yes | yes | yes |
| `Claim` | | yes | yes |
| `ClockedSink` | | yes | |
| `Comparison` | yes | yes | yes |
| `Condition` | | yes | yes |
| `Context` | | yes | yes |
| `ContextPolicy` | yes | yes | yes |
| `ContractFailure` | yes | yes | yes |
| `CrossCheck` | yes | yes | yes |
| `DIFF_ASPECTS` | yes | | |
| `Delay` | | yes | yes |
| `DiffResult` | yes | | |
| `Earful` | yes | | |
| `Effect` | yes | yes | yes |
| `Ends` | | | yes |
| `Expectation` | yes | yes | yes |
| `ExpectationPredicate` | yes | yes | yes |
| `Exploration` | yes | yes | yes |
| `Fault` | | yes | yes |
| `HttpRequest` | yes | yes | yes |
| `HttpRoute` | yes | yes | yes |
| `Intent` | | yes | yes |
| `InvalidRun` | yes | yes | yes |
| `MetamorphicFinding` | yes | | |
| `MetamorphicReport` | yes | | |
| `NoRule` | yes | yes | yes |
| `Plan` | yes | yes | yes |
| `Policy` | | yes | yes |
| `Predicate` | yes | yes | yes |
| `RecordedModel` | yes | yes | yes |
| `Replay` | yes | yes | yes |
| `Reply` | | yes | yes |
| `Report` | yes | | |
| `RunResult` | | yes | yes |
| `Scenario` | | yes | yes |
| `ScriptedModel` | | yes | yes |
| `Tolerance` | yes | yes | yes |
| `ToolCall` | | yes | yes |
| `ToolResult` | | yes | yes |
| `Turn` | yes | yes | yes |
| `UntestedRelease` | yes | yes | yes |
| `UserSpeech` | | yes | yes |
| `Verdict` | yes | | |
| `WorkersUnavailable` | | yes | yes |
| `__version__` | yes | | |
| `check` | yes | | |
| `compare_ledgers` | yes | | |
| `context_op` | yes | yes | yes |
| `cross_check` | | yes | yes |
| `diff` | | yes | yes |
| `diff_environments` | yes | | |
| `diff_runs` | yes | | |
| `effect` | yes | yes | yes |
| `effect_tool` | | yes | |
| `expect` | yes | yes | yes |
| `explore` | | yes | yes |
| `keep` | | yes | yes |
| `ledger_hash` | yes | | |
| `mark_context` | yes | yes | yes |
| `metamorphic` | yes | yes | yes |
| `read_ledger` | yes | | |
| `record` | | yes | yes |
| `replay` | | yes | yes |
| `reply` | | yes | yes |
| `run` | | yes | yes |
| `run_case` | | yes | yes |
| `tool_failed` | | yes | yes |
| `tool_returned` | | yes | yes |
| `tool_succeeded` | | yes | yes |
| `user_ever_said` | | yes | yes |
| `user_said` | | yes | yes |
| `witnessed` | | yes | |
| `write_ledger` | yes | | |

A name in more than one column is one object, imported from any of them. Twelve names are
the exception: `Case`, `RunResult`, `Scenario`, `run`, `run_case`, `explore`,
`cross_check`, `keep`, `replay`, `diff`, `metamorphic` and `record` are each adapter's own. The
nine functions among them have the same signature in both adapters (with `earful.metamorphic`
dispatching to the scenario's adapter or a custom runner), and the three classes are
described per adapter below.

## A scenario

### `Case` for LiveKit

Everything that defines a run of a LiveKit `AgentSession`. Supply either `agent` (a
no-argument factory returning an `Agent`) or `entrypoint` (an unmodified async
`entrypoint(ctx)` function or `module:function` reference). The same case and seed give
the same ledger. `case.check()` raises `ValueError` for a case that contradicts itself,
and every run calls it first.

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | required | Names the case in the ledger and in messages |
| `agent` | `None` | Builds the agent under test. Called with no arguments, once for each run: an agent class, or a function that returns an agent. Mutually exclusive with `entrypoint` |
| `speeches` | `[]` | The scripted user, a list of `UserSpeech` or `Turn` |
| `policy` | `None` | The scripted model: a `ScriptedModel`, or any `Policy` (required to be callable at run time) |
| `intents` | `[]` | `Intent` declarations. Needed for an intent no effect or HTTP route declares, or to authorize more than one effect |
| `effects` | `{}` | Tool name to the `Effect` a call of that tool makes in place of its body |
| `contracts` | `{}` | Contract id to its policy values, such as `{"L1": {"slack_us": 3_000_000}}` ([`contracts.md`](contracts.md#6-the-seven-contracts)) |
| `delays` | `[]` | `Delay` declarations |
| `faults` | `[]` | `Fault` declarations |
| `hangup` | `None` | When the user hangs up, from the origin. No speech may end after it |
| `backend_mode` | `'plain'` | `'plain'` commits every write. `'keyed'` deduplicates a write whose idempotency key has committed |
| `seconds_per_letter` | `0.06` | How long the scripted voice takes for each letter of a word |
| `tts_ttfb` | `0.2` | The scripted voice's time to first audio |
| `tts_synthesis_rate` | `2.0` | Synthesis throughput multiplier for pacing 20 ms voice chunks |
| `context_policy` | `ContextPolicy()` | Declared intentional context transformations for M1 and M2 |
| `http` | `[]` | Ordered `HttpRoute` declarations for application HTTP requests |
| `allow_daemon_threads` | `False` | Allow passive daemon threads during a virtual run. A thread that wakes the loop still invalidates the run |
| `allow_app_errors` | `()` | Recovered application errors to allow by exception name, `where:ExceptionName`, or diagnostic substring. Matching errors remain visible in the ledger and report |
| `vad_min_speech` | `0.05` | How much speech the scripted VAD hears before it reports the start |
| `vad_min_silence` | `0.5` | How much silence it hears before it reports the end |
| `sink_can_pause` | `True` | Whether the audio output says it can pause |
| `min_interruption_duration` | `0.5` | The session's interruption option of that name |
| `false_interruption_timeout` | `2.0` | The session's interruption option of that name |
| `allow_interruptions` | `True` | Whether the user can interrupt the agent: the session's interruption option `enabled` |
| `preemptive_generation` | `True` | Whether the session starts a reply before the user's turn ends: its preemptive generation option `enabled` |
| `min_endpointing_delay` | `0.5` | The session's endpointing `min_delay` |
| `max_endpointing_delay` | `6.0` | The session's endpointing `max_delay` |
| `drain_delay` | `5.0` | How long the run goes on after the last transcript, or after a hangup. Without a hangup the run then waits, within `drain_timeout`, until the agent is quiet (no tool running, no reply generated or played), every backend write under way has its outcome and every L1 deadline has passed. The session is then asked to finish and close |
| `drain_timeout` | `30.0` | How long the agent has to fall quiet, and the session to close. A run still busy `drain_timeout` after the scenario records `stalled` on `run.end` and fails `L1/stalled`; a write with no outcome, or a loop that never waits, makes the run invalid. An L1 deadline later than it is not waited for (`run-ended`) |
| `entrypoint` | `None` | Unmodified async `entrypoint(ctx)` callable, `AgentServer`/`WorkerOptions` instance, or `module:function` reference. Runs inside an in-memory `JobContext` and `Room`, substituting providers (including `RealtimeModel`) in place. Mutually exclusive with `agent` |
| `prewarm` | `None` | Sync or async worker initializer, supplied as a callable or `module:function`. Automatically extracted from an `AgentServer`/`WorkerOptions` entrypoint when omitted. The entrypoint can read its results from `ctx.proc.userdata` |
| `room_name` | `'earful-room'` | Virtual room name supplied to `entrypoint(ctx)` |
| `room_metadata` | `''` | Virtual room metadata string supplied on `ctx.room.metadata` |
| `job_metadata` | `''` | Job metadata string supplied on `ctx.job.metadata` |
| `participant_identity` | `'caller'` | Identity of the virtual remote participant |
| `participant_metadata` | `''` | Metadata string on the virtual remote participant |
| `participant_attributes` | `{}` | Attributes dict on the virtual remote participant |
| `participant_kind` | `None` | Explicit participant kind constant (e.g. `PARTICIPANT_KIND_SIP`), or `None` to infer SIP when `participant_attributes` has `sip.*` keys |
| `sink` | `ClockedSink` | The class of the audio output. A subclass models a faulty output |
| `session_kwargs` | `{}` | Further `AgentSession` options, of those [`compatibility.md`](compatibility.md#the-options-earful-models-on-livekit) lists. Any other is refused |
| `scripted_turns` | `True` | Earful uses separate scripted providers and silence-based turn detection. The result describes the session. Setting this to `False` refuses a session whose turn detector Earful cannot run. |

### `Case` for Pipecat

Everything that defines a run of a Pipecat pipeline
([`pipecat.md`](pipecat.md#a-first-scenario)). Supply either `bot` or `entrypoint`. The
fields `name` through `http`, and the two `drain` fields, mean what they mean for
LiveKit.

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | required | Names the case in the ledger and in messages |
| `bot` | `None` | The application. Called once for each run with Earful's model service: it registers its function handlers there and returns the `LLMContext` the bot starts with. Mutually exclusive with `entrypoint` |
| `speeches` | `[]` | A list of `UserSpeech` or `Turn` |
| `policy` | `None` | The scripted model (required to be callable at run time) |
| `intents` | `[]` | `Intent` declarations |
| `effects` | `{}` | Function name to the `Effect` a call of that function makes in its place |
| `contracts` | `{}` | Contract id to its policy values |
| `delays` | `[]` | `Delay` declarations |
| `faults` | `[]` | `Fault` declarations |
| `hangup` | `None` | When the user hangs up. The pipeline is then cancelled |
| `backend_mode` | `'plain'` | `'plain'` or `'keyed'` |
| `seconds_per_letter` | `0.06` | How long the scripted voice takes for each letter of a word |
| `tts_ttfb` | `0.2` | The scripted voice's time to first audio |
| `tts_synthesis_rate` | `2.0` | Synthesis throughput multiplier for pacing 20 ms voice chunks |
| `context_policy` | `ContextPolicy()` | Declared intentional context transformations for M1 and M2 |
| `http` | `[]` | Ordered `HttpRoute` declarations for application HTTP requests |
| `allow_daemon_threads` | `False` | Allow passive daemon threads during a virtual run. A thread that wakes the loop still invalidates the run |
| `allow_app_errors` | `()` | Recovered application errors to allow by exception name, `where:ExceptionName`, or diagnostic substring. Matching errors remain visible in the ledger and report |
| `vad_start_secs` | `0.2` | Pipecat's `VADParams.start_secs`, for the scripted VAD |
| `vad_stop_secs` | `0.2` | Pipecat's `VADParams.stop_secs`, for the scripted VAD |
| `tts_word_timestamps` | `None` | Word timestamps. Defaults to on with `bot=` and follows the application voice with `entrypoint=` |
| `user_speech_timeout` | `0.6` | The timeout of `SpeechTimeoutUserTurnStopStrategy`. A pipeline of the case's own has to be built with the same value |
| `user_turn_stop_timeout` | `5.0` | The user aggregator's `user_turn_stop_timeout`, held to the same rule |
| `drain_delay` | `5.0` | How long the run goes on after the last transcript, or after a hangup. Without a hangup the run then waits as on LiveKit, and the pipeline is sent an `EndFrame` |
| `drain_timeout` | `30.0` | How long the bot has to fall quiet, and the pipeline to end. A run still busy `drain_timeout` after the scenario records `stalled` on `run.end` and fails `L1/stalled`; a write with no outcome, or a loop that never waits, makes the run invalid |
| `pipeline` | `None` | A function from `Ends` to the pipeline's processors in order, or to a `Pipeline` of them. `None` runs Earful's standard seven ([`pipecat.md`](pipecat.md#your-own-pipeline)) |
| `entrypoint` | `None` | Unmodified async `run_bot(transport, runner_args)`, 1-arg `run_bot(transport)`, or `bot(runner_args)` (using `create_transport`) callable or `module:function` reference. Virtualizes transport, STT/LLM/TTS, VAD, turn analyzer and `OpenAIRealtimeLLMService` in place. Mutually exclusive with `bot` |
| `runner_args_body` | `{}` | Initial `runner_args.body` payload passed to `entrypoint` |
| `session_id` | `'earful-session'` | Session identifier supplied on `runner_args.session_id` |

### `UserSpeech`

One scripted user utterance. `start` and `end` count from the origin, the first audio
frame the scripted providers receive. `UserSpeech.after_reply(...)` returns a `Turn` with the same arguments as its constructor.

| Field | Default | Meaning |
| --- | --- | --- |
| `start` | required | When the user starts speaking |
| `end` | required | When the user stops |
| `transcript` | required | What the scripted speech-to-text delivers. Empty for noise: the VAD fires and no transcript follows |
| `stt_delay` | `0.2` | How long after `end` the final transcript arrives |
| `expects_reply` | `None` | Whether the turn is owed a response (L1). `None` means yes for a speech with a transcript that is not a backchannel |
| `backchannel` | `False` | The user acknowledges and does not take the floor |
| `retires` | `()` | The intents this turn corrects or cancels (A1) |

### `Turn`

Place a user utterance relative to the preceding conversation on the virtual clock.

| Field | Default | Meaning |
| --- | --- | --- |
| `transcript` | required | Words the recognizer delivers, or an empty string for noise |
| `gap` | `0.8` | Seconds after the previous activity settles |
| `duration` | `None` | Seconds of speech. Earful estimates 0.35 seconds per word with a minimum of 0.8 seconds |
| `barge_in` | `None` | Seconds from the start of the preceding reply's playout, including an opening greeting |
| `stt_delay` | `0.2` | Seconds from the end of speech to the final transcript |
| `expects_reply` | `None` | Whether the agent owes a response, as on `UserSpeech` |
| `backchannel` | `False` | The speaker acknowledges the agent and lets it keep the floor |
| `retires` | `()` | Intent names this turn corrects or cancels |

### `Intent`

A logical action the user wants done. A declared `Effect` declares its intent with it, so
an `Intent` is written out only to name tools that write through `effect` themselves, or
to change `authorized`.

| Field | Default | Meaning |
| --- | --- | --- |
| `intent` | required | Its name, as `effect`, `Effect` and a claim use it |
| `tools` | `()` | The tools that carry it out |
| `authorized` | `1` | How many durable effects the scenario allows for it (A2) |

### `Delay`

A provider delay declared as data, in place of what the scenario's code asks for.

| Field | Default | Meaning |
| --- | --- | --- |
| `of` | required | `'llm.ttft'`, `'llm.duration'`, `'tts.ttfb'` or `'backend.latency'` |
| `nth` | required | Which model call, utterance or backend write, counted from 1 |
| `seconds` | required | The delay |

### `Fault`

A fault declared for one backend write or provider event
([`search.md`](search.md#faults) says what each does).

| Field | Default | Meaning |
| --- | --- | --- |
| `of` | required | Backend: `'backend.error'`, `'backend.timeout'`, `'backend.drop'`, `'backend.stall'`, `'backend.applied_then_error'`. HTTP: `'http.connection_reset'`, `'http.connection_aborted'`, `'http.connection_refused'`. Provider: `'stt.trailing_interim'`, `'stt.revise'`, `'llm.stall'`, `'llm.cancelled_stream'`, `'llm.tool_only'`, `'tts.drop_word_events'`, `'tts.burst'`, `'tts.stall'`, `'tts.reconnect_delay'`, `'turn.early_eou'`, `'turn.late_eou'`. Lifecycle: `'user.mid_speech_hangup'`, `'client.duplicate_write'`, `'session.close_with_write_pending'`. On an HTTP route each is what a server does ([`testing.md`](testing.md#running-an-existing-application-with-http)) |
| `nth` | required | Which occurrence, counted from 1 |
| `seconds` | `None` | Fault timing parameter in seconds (wait, delay, or cutoff). Must be `None` for `'backend.error'`, `'backend.stall'`, `'backend.applied_then_error'`, `'http.connection_refused'`, `'llm.tool_only'`, `'tts.burst'`; optional for `'http.connection_reset'`, `'tts.drop_word_events'`, `'llm.cancelled_stream'`, `'user.mid_speech_hangup'`, `'client.duplicate_write'`, `'session.close_with_write_pending'`; required for all other fault kinds |
| `applied` | `False` | `'backend.stall'` only: the server applies the write at read |

### `ContextPolicy`, `mark_context` and `context_op`

Declares intentional transformations an application makes to its model context so M1 and
M2 distinguish them from unintended corruption (`undeclared-context-transform`).

| Parameter | Default | Meaning |
| --- | --- | --- |
| `window` | `'all'` | `'all'` keeps every turn; `'sliding'` permits evicting older turns |
| `min_kept_turns` | `1` | Minimum delivered user turns retained when `window='sliding'` |
| `allow_system_injections` | `True` | Whether injected system/developer messages beyond item 0 are allowed |
| `allow_synthetic_turns` | `False` | Whether uncorrelated user or assistant messages are allowed |
| `allow_synthetic_tools` | `False` | Whether tool call/result items without matching model/tool events are allowed |
| `redact_patterns` | `()` | Sequence of `(regex_pattern, replacement)` pairs applied before M1/M2 text comparison |
| `compact_tool_outputs` | `False` | Whether modified/compacted tool result text is accepted by M2 rule d |
| `handoff` | `'inherit'` | `'inherit'` expects shared context across handoffs; `'fresh_allowed'` permits fresh contexts on handoff |

```python
def mark_context(items, *, reason="custom"): ...
def context_op(reason="custom"): ...
```

`mark_context` annotates one or more chat items in place and returns them unchanged so it
can be used inline when mutating a context. `context_op` is a context manager that marks
context edits made within its block. Both attach `reason` as `context_op` on the recorded
ledger item.

### `Scenario`

A scenario's code: the function that builds its `Case`, and the `module:function` name
that function has, if it has one. `run`, `explore` and `cross_check` take a `Scenario`
wherever they take a case, and build one from anything else they are given.

```python
class Scenario:
    def of(source) -> Scenario: ...
    def default(self, seed=0): ...
    def build(self, data): ...
    def run(self, data): ...
```

`Scenario.of` is a class method. It takes a `module:function` reference, a function that
returns a `Case`, or a `Case`, and raises `TypeError` for anything else. `make` is the
function and `reference` its name, `None` for a scenario built inline. `default` gives
the scenario as its author wrote it, as an `earful.case/1` document. `build` gives the
`Case` such a document describes, and `run` runs it and returns the ledger.

## The scripted model

### `ScriptedModel`

A model as ordered rules. The first rule whose condition holds gives the reply.

```python
class ScriptedModel:
    def when(
        self, condition, answer=None, *, say="", call=(), claims=(), ttft=None, duration=None
    ) -> ScriptedModel: ...
    def otherwise(
        self, answer=None, *, say="", call=(), claims=(), ttft=None, duration=None
    ) -> ScriptedModel: ...
```

Both return a new model, so a model is built as one chained expression. A reply is given
as a `Reply`, or by its parts as `reply` takes them. Giving both, or neither, raises
`ValueError`. So does `when` after `otherwise`, and a second `otherwise`. A model called
with a context no rule matches, and with no `otherwise`, raises `NoRule`, and the run is
invalid ([`troubleshooting.md`](troubleshooting.md#the-scripted-model-has-no-rule-for-a-context)).

### Conditions

```python
def user_said(*phrases) -> Condition: ...
def user_ever_said(*phrases) -> Condition: ...
def tool_returned(tool=None) -> Condition: ...
def tool_succeeded(tool=None) -> Condition: ...
def tool_failed(tool=None) -> Condition: ...
```

| Condition | Holds when |
| --- | --- |
| `user_said` | The latest user message contains one of the phrases, in any case |
| `user_ever_said` | Some user message in the context contains one |
| `tool_returned` | The context holds a result of the tool, a success or an error |
| `tool_succeeded` | It holds a result of the tool that is not an error |
| `tool_failed` | It holds results of the tool and every one is an error |

With no tool named, the last three mean any tool. `user_said()` and `user_ever_said()`
with no phrase raise `ValueError`.

A `Condition` is a named test of a context. It is called with a `Context` and returns a
bool, and it combines with `&`, `|` and `~`. Any function from a `Context` to a bool can
stand where a condition is taken, and `Condition(test, name)` gives one a name for the
message that lists a model's rules.

### `Context`

What the model is shown for one call.

| Attribute | Meaning |
| --- | --- |
| `items` | The item summaries, as a policy function receives them |
| `user_turns` | The text of every user message, oldest first |
| `last_user_turn` | The text of the latest user message. Empty if there is none |
| `assistant_turns` | The text of every assistant message, oldest first |
| `tool_results` | Every tool result as a `ToolResult`, oldest first |
| `results_of` | A method: the results of one tool, or of every tool with no name given |

### `ToolResult`

One tool result in a context, as the framework presented it to the model.

| Attribute | Meaning |
| --- | --- |
| `name` | The tool's name, or `None` where the framework gives none |
| `output` | The result text |
| `call_id` | The id of the call it answers |
| `failed` | The framework marked it as an error |

### `reply`

```python
def reply(say="", *, call=(), claims=(), ttft=None, duration=None) -> Reply: ...
```

Builds a `Reply` from plain values. `call` is a tool's name, a `(name, arguments)` pair
with the arguments as a dict, a `ToolCall`, or a list of these. A claim is an intent's
name, which claims the whole text, or a `Claim`. `ttft` and `duration` left as `None`
take the defaults of `Reply`.

### `Reply`

| Field | Default | Meaning |
| --- | --- | --- |
| `text` | `''` | What the model says |
| `tool_calls` | `()` | The `ToolCall`s it makes |
| `ttft` | `0.1` | Its time to first token |
| `duration` | `0.3` | Its total generation time. Never shorter than `ttft` in a run |
| `claims` | `()` | The `Claim`s the text carries |

### `ToolCall`

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | required | The tool the model calls |
| `arguments` | required | The arguments as JSON text |
| `call_id` | `None` | The call's id. The scripted model assigns one where it is left out |

### `Claim`

A span of a reply that tells the user an intent succeeded. A3 checks it against the
backend.

| Field | Default | Meaning |
| --- | --- | --- |
| `intent` | required | The intent claimed |
| `first_word` | `0` | The first word of the span, counted from 0 |
| `last_word` | `None` | The last word of the span, included. `None` means the reply's last word |

### `Policy`

The type of a model policy: a function from the context, as a list of item summaries, to
a `Reply`. A `ScriptedModel` is one. An item summary is a dict with `type` and `id`, and
further keys by type ([`ledger.md`](ledger.md#llm-the-scripted-model)). The same context
has to give the same reply.

### `RecordedModel`

A callable `Policy` loaded from an `earful.cassette/1` JSON file. It looks up the
canonical context first, then tries with receipt tokens such as `R4` normalized
to `R#`. Pass `normalize_receipts=False` to use exact context lookup only. A context
absent from the cassette goes to `fallback(items)` when provided. The optional
`claims` maps intent names to phrases or takes `(Context, Reply)` and returns intent
names or `Claim` spans. It annotates replies that have no recorded claims.

| Attribute | Meaning |
| --- | --- |
| `from_file` | Class method with the same options as the constructor |

### `CassetteRecorder`

A callable that wraps `completer(items)` and collects the replies it supplied.
It accepts optional `claims` and `model_name` keyword arguments.

| Attribute | Meaning |
| --- | --- |
| `save` | Writes the cassette to the given path and returns that path |

### `NoRule`

A `LookupError` raised when a policy has no reply for the context. A `ScriptedModel`
can add an `otherwise()` rule and a `RecordedModel` can take a `fallback` policy.

## Side effects

### `effect`

```python
def effect(intent, payload=None, *, key=None, latency=0.0) -> str: ...
```

A coroutine. It requests one durable write for `intent` from the backend of the run in
progress and returns its receipt. `key` is the idempotency key and `latency` how long the
write takes to commit. It raises `BackendError` for a write the scenario declares
rejected, `BackendTimeout` for one whose caller the scenario declares gives up, and
`RuntimeError` outside a run.

### `Effect`

One durable write declared for a tool. By default it replaces the tool body.

| Field | Default | Meaning |
| --- | --- | --- |
| `intent` | required | The logical action the write is for |
| `payload` | `None` | A function from the call's arguments to what is written. `None` writes the arguments |
| `key` | `None` | The idempotency key: a string, or a function from the arguments to one |
| `result` | `None` | A function from the receipt and the arguments to what the tool returns. `None` returns the receipt |
| `latency` | `0.0` | How long the backend takes to commit |
| `target` | `None` | An async callable named by `"module:qualname"` or `(owner, "attribute")`. The real tool runs and the callable makes the write using its own bound arguments |
| `run_body` | `False` | Make the write before running the tool body. Use the body’s result unless `result` overrides it |

Set at most one of `target` and `run_body`. Each target is patched for the duration of
the run. An empty intent or a negative latency raises `ValueError`.

### `HttpRoute`

An application endpoint handled by the scripted HTTP transport. The first matching route
serves the request. URL matching ignores the query string and fragment.

| Field | Default | Meaning |
| --- | --- | --- |
| `method` | required | Case-insensitive HTTP method. `"*"` matches any method |
| `url` | required | Full URL or a path on any host. Accepts glob wildcards and named `{parameters}` |
| `intent` | `None` | Nonempty name for a durable write. `None` serves a read-only response |
| `tools` | `()` | Tool names to associate with the intent for checking effects |
| `key_header` | `'Idempotency-Key'` | Case-insensitive header to use for the idempotency key, or `None` |
| `key` | `None` | Optional function from request to key, taking precedence over `key_header` |
| `payload` | `None` | Optional function from request to a JSON object. By default the write merges path parameters and the JSON object body, or keeps non-object JSON in `body` |
| `response` | `None` | JSON, text, bytes, or a `(status, headers, body)` tuple. A callable takes the request and, for a write, its receipt. The default write response contains the receipt and JSON object fields |
| `status` | `200` | Default success status |
| `error_status` | `503` | Default status after a backend rejection |
| `error_body` | `None` | Body after a backend rejection. Defaults to `{"error": "service unavailable"}` |
| `latency` | `0.0` | Virtual response or backend write latency in seconds |

### `HttpRequest`

The request passed to a route's key, payload or response function.

| Field | Default | Meaning |
| --- | --- | --- |
| `method` | required | Uppercase HTTP method |
| `url` | required | Full request URL |
| `path` | required | URL path |
| `query` | required | Decoded query values by name, with repeated values in a tuple |
| `headers` | required | Request headers with lowercase names |
| `body` | required | Raw request bytes |
| `json_body` | required | Parsed JSON or `None` when decoding fails or there is no body |
| `path_params` | required | Decoded values of named parameters matched by the route |

### `BackendError`

A `RuntimeError`. The backend rejected a write and nothing was committed.

### `BackendTimeout`

A `TimeoutError`. The caller stopped waiting for a write. The write may still have
committed.

### `effect_tool`

```python
def effect_tool(intent, *, payload=None, key=None, result=None, latency=0.0): ...
```

LiveKit only. A decorator that puts an `Effect` declaration on the tool itself, under
`function_tool`. Outside a run the decorated tool is the tool as written. It raises
`TypeError` on a tool that is already witnessed. A declaration in `Case.effects` for the
same tool is used over it.

### `witnessed`

```python
def witnessed(fn, *, name=None, effect=None): ...
```

LiveKit only. Wraps an async tool function so that each call in a run is recorded. A run
does this for every function tool of the agent and of the session, so a test seldom
calls it. Wrapping twice changes nothing. It raises `TypeError` for a function that is
not async.

## Running

### `run`

```python
def run(source, *, data=None, seed=None) -> RunResult: ...
```

Runs a scenario once on the virtual clock. `source` is a `Case`, a function that returns
one, or a `module:function` reference. `seed` is 0 when left out. `data` is a case as data
(`earful.case/1`), such as the example of a broken rule a search gives, and is run with
the scenario's code and the seed it holds. A different `seed` with it is refused, and so
is a case made for another scenario than `source`. A delay
or fault declared for a model call, utterance or write the run never reached is named in a
`UserWarning`. It raises `InvalidRun` for a run that is not valid evidence, and
`ValueError` for a scenario or a case that is refused before it runs.

### `run_case`

```python
def run_case(case, seed=0, *, virtual=True, require_valid=True) -> RunResult: ...
```

What `run` calls with the `Case` it has built. `require_valid=False` returns an invalid
run in place of raising `InvalidRun`. `virtual=False` runs on the real clock, with
nothing patched. Such a run is never valid evidence, and `cross_check` is the use for it.

### `RunResult`

| Attribute | Adapter | Meaning |
| --- | --- | --- |
| `case` | both | The case's name |
| `seed` | both | The seed of the run |
| `ledger` | both | The run's ledger. `ledger.events` is the list of events |
| `events` | both | The same list |
| `hash` | both | The ledger hash ([`ledger.md`](ledger.md#hashing)) |
| `invalid` | both | Why the run is not valid evidence. Empty for a valid run |
| `harness_errors` | both | The errors Earful's own simulation recorded |
| `report` | both | The `Report` of checking the ledger |
| `assert_contracts` | both | A method, below |
| `versions` | both | The releases of the framework (`livekit-agents` / `pipecat-ai`), Python and platform |
| `clock` | both | The pydantic fields the virtual clock was given to, and those it could not be |
| `stamp_errors` | both | Audio samples that reached the output altered |
| `executor_calls` | both | Pieces of work the run handed to a thread pool |
| `underruns` | LiveKit | Times playout ran ahead of its audio |
| `framework_warnings` | both | The warnings the framework logged during the run, whatever level its loggers are set to |

```python
class RunResult:
    def assert_contracts(self, *, allow=(), require=()): ...
```

Raises `ContractFailure` if a rule broke that `allow` does not name, or if a contract in
`require` ended with no pass or fail. `allow` takes rules as `CONTRACT/RULE` and
`require` takes contract ids, each as one string or a list
([`testing.md`](testing.md#4-one-run)). A rule or a contract that does not exist raises
`ValueError`.

### `InvalidRun`

A `RuntimeError`. The run finished and may not be used as evidence
([`ledger.md`](ledger.md#validity)). `reasons` lists why and `result` holds the
`RunResult`, so the ledger can still be read.

### `CaseRefused` and `UntestedRelease`

`CaseRefused` is a `ValueError` naming a scenario or saved case the adapter declined.
`UntestedRelease` is a warning issued when importing an adapter on a framework release
inside its supported range that the test matrix does not cover.

### `record`

```python
def record(
    source, output=None, *, model="gpt-4o-mini", base_url=None,
    api_key=None, completer=None, claims=None, seed=None,
): ...
```

Runs a scenario once with a live Chat Completions model and returns the saved cassette
path. The application still runs with scripted providers and backend. A supplied
`completer(items)` returns a `Reply` and replaces the live call. The default output is
`<case name>.cassette.json` or the path of the case's existing `RecordedModel`.
An existing recorded policy also supplies its claims when `claims` is omitted.

### `explore`

```python
def explore(
    source,
    *,
    data=None,
    seed=None,
    workers=None,
    variables=(
        "speech.position",
        "llm.ttft",
        "llm.duration",
        "tts.ttfb",
        "backend.latency",
        "user.hangup",
    ),
    faults=None,
    fault_profile=None,
    pairs=False,
    profiles=0,
    random=0,
    speeches=None,
    moments=None,
    words=True,
    max_runs=None,
    planned=None,
    delay_limit_us=10000000,
    wait_us=1000000,
    stretch_us=1500000,
    expect=(),
    metamorphic=False,
    preset=None,
): ...
```

Searches a scenario for the timings and faults at which it breaks a contract
([`search.md`](search.md#3-the-boundary-scheduler)) and returns an `Exploration`.

| Argument | Meaning |
| --- | --- |
| `data` | A case as data to search from, in place of the scenario as written. A case made for another scenario than `source` is refused |
| `seed` | The seed of the scenario as written, 0 when left out. A case given as `data` holds its own, and a different `seed` with it is refused |
| `workers` | Worker processes to run the cases in. 0 runs them in this process, and more needs a scenario that can be imported ([`testing.md`](testing.md#6-where-a-scenario-lives)). Left out, a scenario that can be imported gets one per processor, or what `EARFUL_WORKERS` says, and this process where workers cannot start |
| `variables` | The kinds of time to move. `'speech.end'` and `'speech.stt_delay'` can be added |
| `faults` | Explicit sequence of faults to inject (`None` selects `fault_profile` or `'backend'` defaults) |
| `fault_profile` | Named fault set: `'backend'` (default), `'providers'`, `'lifecycle'`, or `'all'` |
| `pairs` | Also try two changes at once |
| `profiles` | How many seeded redraws of the provider delays to move the speeches under, 0 or more |
| `random` | Number of seeded multi-fault and timing samples to draw. An eligible failure is automatically reduced |
| `speeches` | The indices of the speeches to move, from 0. `None` moves every one. An index the case does not have raises `ValueError` |
| `moments` | The handles of a speech to place: `'vad_start'`, `'interrupt'`, `'transcript'`, `'vad_end'`, `'turn_end'`. `None` places every one. Any other name raises `ValueError` |
| `preset` | `"quick"` uses exact transitions and skips word ends. `None` and `"standard"` use the standard schedule. `"thorough"` enables pairs and samples all five offsets at word ends |
| `words` | Whether the end of each played word is a boundary |
| `max_runs` | A budget of runs. A search it stops is not `complete` |
| `planned` | A function that is handed the search's plan before the cases run. `print` shows it |
| `delay_limit_us` | The longest a delay or a wait is made ([`search.md`](search.md#3-the-boundary-scheduler)) |
| `wait_us` | How long the caller of a write with a timeout or a drop waits |
| `stretch_us` | How long `pairs` or the `"thorough"` preset makes a slow write or generation, up to `delay_limit_us`. 0 makes none slow |
| `expect` | Sequence of `Expectation` objects evaluated on every candidate alongside the seven contracts |
| `metamorphic` | `True` (or a sequence of relation names) to also run zero-config metamorphic checks on the scenario |

It raises `ValueError` for an unknown variable or fault, for a negative wait or stretch,
for a delay limit below 1, for a negative `workers`, for
`workers` with a scenario that cannot be imported, and for a case that cannot be run as
given. It raises `WorkersUnavailable` where worker processes cannot be used.

### `metamorphic`

```python
def metamorphic(
    source,
    *,
    data=None,
    seed=None,
    relations=("noise-invariance", "retry-idempotency"),
    shrink=True,
    max_runs=None,
    wait_us=1000000,
): ...
```

Runs zero-config metamorphic relations (`'noise-invariance'` and `'retry-idempotency'`) on
a scenario and returns a `MetamorphicReport` containing a `MetamorphicFinding` per
relation (with `predicate`, `status`, `reasons`, `case`, `minimal`, `windows`, `steps` and
`candidates_tried`). `earful.metamorphic` accepts either a scenario (dispatching to its
adapter) or `(case_dict, run_fn)`.

### `diff`, `compare_ledgers`, `diff_runs` and `diff_environments`

```python
def diff(
    source_a,
    source_b,
    *,
    data=None,
    seed=None,
    aspects=("effects",),
    variables=(
        "speech.position",
        "llm.ttft",
        "llm.duration",
        "tts.ttfb",
        "backend.latency",
        "user.hangup",
    ),
    faults=(),
    fault_profile=None,
    max_runs=None,
    shrink=True,
    random=0,
    workers=None,
): ...
def compare_ledgers(events_a, events_b, *, aspects=("effects",)): ...
def diff_runs(
    case,
    run_a,
    run_b,
    *,
    aspects=("effects",),
    variables=(
        "speech.position",
        "llm.ttft",
        "llm.duration",
        "tts.ttfb",
        "backend.latency",
        "user.hangup",
    ),
    faults=(),
    fault_profile=None,
    offsets_us=(-10000, -2000, 0, 2000, 10000),
    wait_us=1000000,
    max_runs=None,
    shrink=True,
    label_a="A",
    label_b="B",
    random=0,
    each_a=None,
    each_b=None,
): ...
def diff_environments(
    scenario,
    env_a,
    env_b,
    *,
    case=None,
    seed=0,
    aspects=("effects",),
    variables=(
        "speech.position",
        "llm.ttft",
        "llm.duration",
        "tts.ttfb",
        "backend.latency",
        "user.hangup",
    ),
    faults=(),
    fault_profile=None,
    offsets_us=(-10000, -2000, 0, 2000, 10000),
    wait_us=1000000,
    max_runs=None,
    shrink=True,
    random=0,
    workers=None,
): ...
```

Differential search tries exact transitions from both baselines first, then their
nearby offsets and single faults. `random` adds seeded combinations. `each_a` and
`each_b` accept ordered map functions for batches. The first divergence in candidate
order is the one reduced, including when several workers finish out of order.

Compares two implementations, two recorded ledgers, or two Python interpreters across any
subset of `DIFF_ASPECTS` (`('effects', 'spoken', 'liveness', 'verdicts', 'memory')`).
`compare_ledgers` returns a list of `AspectDiff` (`aspect`, `detail`); `diff`, `diff_runs`
and `diff_environments` return a `DiffResult` (`diverged`, `aspects`, `label_a`,
`label_b`, `original_diverged`, `differences`, `found_case`, `minimal_case`, `steps`,
`windows`, `candidates_tried`, `runs_a`, `runs_b`, `errors`, `describe()`, `to_json()`).

### `WorkersUnavailable`

A `RuntimeError`. Worker processes could not be started, or one died. The message says
which and what to do ([`troubleshooting.md`](troubleshooting.md#worker-processes)).

### `cross_check`

```python
def cross_check(source, *, data=None, seed=None, runs=3, tolerance=None): ...
```

Runs the case once on the virtual clock and `runs` times on the real clock, and returns a
`CrossCheck` ([`testing.md`](testing.md#10-on-the-real-clock)). `tolerance` is an
`earful.core.crosscheck.Tolerance`, by default `Tolerance(time_us=100_000, words=1)`. A
real-clock run takes as long as the conversation it scripts. It raises `InvalidRun` if
the virtual run is not valid evidence, and `ValueError` for `runs` below 1.

### `keep`

```python
def keep(found, rule, directory, *, repeats=3): ...
```

Reduces a case of the search `found` that breaks `rule` and writes it to `directory` as a
bundle ([`search.md`](search.md#6-the-bundle-earfulbundle1)). `rule` is `CONTRACT/RULE` or a
`Predicate`. It returns the `Bundle` as read back. It raises `ValueError` if the scenario
cannot be imported, if no case of the search breaks the rule, and if the failure does not
repeat. Nothing is written then.

### `replay`

```python
def replay(directory, *, repeats=3): ...
```

Checks every file of a bundle and runs its reduced case `repeats` times on the installed
release. It returns a `Replay`. It imports and runs the scenario the bundle names, so
replay only bundles you trust. A bundle that fails a check raises `ValueError`. A kept
delay or fault that a run never reached is listed in `unapplied`, and such a replay is
not `clean`.

## Results

### `Report`

What the checker returns for one ledger.

| Attribute | Meaning |
| --- | --- |
| `run` | The run id |
| `session_scope` | What the LiveKit ledger records about the scripted session. Empty when the header does not identify one. |
| `valid` | Whether the run is valid evidence |
| `invalid` | Why it is not. An invalid run has no results |
| `results` | Contract id to its result: `outcome`, `policy`, `verdicts` and `notes` (plus `"expect"` when custom expectations were checked) |
| `tool_errors` | Lines naming exceptions raised inside witnessed tools |
| `app_errors` | Lines naming exceptions that escaped application code outside witnessed tools (`app.raised`) |
| `unheard` | Speeches whose audio reached no active recognizer |
| `pending` | Application tasks and timers still running when the run ended |
| `unapplied` | Declared effects, delays and faults the run never reached |
| `fault_targets` | What each declared fault hit in this run |
| `http_retries` | Automatic HTTP client retries observed by the byte server (`http.requested` with `retry_of`) |
| `outcome` | A method: the outcome of one contract |
| `outcomes` | A method: contract id to outcome |
| `failures` | Every failed `Verdict`. Empty for an invalid run, which has no verdicts: read `valid` first, or use `assert_contracts`, which fails on an invalid run |
| `broken` | A method: every rule a failed verdict names, as `CONTRACT/RULE` |
| `lost` | A method: every code of evidence lost a verdict carries, as `CONTRACT/CODE`. An assertion fails on each unless `allow` names it |
| `lines` | A method: the report as lines of text |
| `unjudged` | A method: each contract of those named that has no pass or fail, and why |
| `assert_contracts` | A method: as on a `RunResult`. It also raises for an invalid run |
| `to_json` | A method: the report as plain data (`earful.report/3`) |

An outcome is `'pass'`, `'fail'`, `'unobservable'` (evidence lost) or `'not_exercised'`
(nothing to judge) ([`contracts.md`](contracts.md#5-verdicts)).

### `Verdict`

The outcome of one contract for one instance.

| Attribute | Meaning |
| --- | --- |
| `contract` | The contract id |
| `instance` | What was judged, such as `{"intent": "book-table"}` |
| `outcome` | `'pass'`, `'fail'`, `'unobservable'` or `'not_exercised'` |
| `summary` | One sentence |
| `findings` | Each with the `rule` it names, a `detail` and the `seqs` of its events. A verdict that was not judged has one per reason, with its `code` |
| `evidence` | The `seq` of every event the verdict rests on |
| `witnesses` | The sources of those events |
| `measures` | What was measured |
| `flags` | Qualifications, such as `judged_on_final_history` or `silenced_by_a_tool` |

### `ContractFailure`

An `AssertionError`, raised by `assert_contracts`. Its text is the report.

### `Predicate`, `expect`, `Expectation` and `ExpectationPredicate`

A `Predicate` names a contract rule that a run breaks: `Predicate("A2", "rule")`.
`Predicate.parse("A2/rule")` gives the same and raises `ValueError` for a rule no
contract has. `str` of one is `CONTRACT/RULE`.

`expect` builds named temporal properties (`Expectation(name, formula)`) over ledger
events, using selectors (`expect.event`, `expect.user_speech`, `expect.model_call`,
`expect.tool_call`, `expect.effect_committed`, `expect.word_played`,
`expect.sink_audible`, `expect.agent_state`) and combinators (`expect.always`,
`expect.never`, `expect.eventually`, `expect.within`, `expect.before`,
`expect.previously`, `expect.henceforth`, `expect.holds_until`, plus `&`, `|`, `~`,
`>>`). Pass expectations to `check(events, expect=[...])` or
`explore(..., expect=[...])`. `ExpectationPredicate` adapts an `Expectation` into a
searchable `Predicate` named `expect/<name>`.

`Formula.to_json()` returns a declarative formula tree. `Formula.from_json()` rebuilds
its selectors, temporal bounds and Boolean operators. `Expectation.to_json()` includes
the expectation name with the tree, and `Expectation.from_json()` restores both.
Freezing a Python callable matcher raises `ValueError`.

### `Exploration`

What `explore` returns.

| Attribute | Meaning |
| --- | --- |
| `case` | The case the search started from, as data |
| `assert_contracts` | A method: raises `ContractFailure` if a rule broke, if the search has `no_verdict`, or if the case as given has no pass or fail for a contract in `require`. Takes `allow` and `require` as a `RunResult` does |
| `breaks` | A method: each broken rule as a `Break` |
| `describe` | A method: what the search found, as text |
| `predicates` | A method: every rule some case broke |
| `windows` | A method: how wide a rule's failure is, as a list of windows |
| `coverage` | A method: for each handle, the kinds of transition it was put beside and those it never was |
| `summary` | A method: the counts as plain data |
| `not_judged` | A method: why cases could not be judged, grouped by reason |
| `complete` | False if `max_runs` was spent first |
| `nothing_judged` | Whether the search judged no case: it tried none, or could judge none it tried |
| `by_contract` | A method: for each contract, how many cases judged gave it `pass`, `fail`, `not_exercised` and `unobservable` |
| `errored` | How many of the cases tried raised |
| `unread` | The runs made to find where to put things that could not be judged, each with its `run` (which one) and its `outcome` |
| `unreadable` | How many of those raised or were not valid evidence |
| `no_verdict` | Whether the search cannot pass whatever it found: `nothing_judged`, `errored`, `unreadable`, or not `complete` |
| `metamorphic` | The `MetamorphicReport` when `explore(..., metamorphic=True)` ran, or `None` |
| `shrunk` | Reduced random failures by predicate, with the resulting `case`, `differences`, `windows`, and `complete` status |

A `Break` has the `predicate`, how many `candidates` break it, whether it breaks
`everywhere`, what was `changed`, its `windows`, an `example` case as data with `what`
was changed in it, the checker's `details` for that example, and `instants_only`.
`run(scenario, data=one.example)` runs the example again.

### `Plan`, `Bundle` and `Replay`

`Plan` is passed to `explore(..., planned=...)` before candidates run: its `candidates`,
`placements`, `faults`, `pairs`, `profiles` and `text()` summarize the scheduled search.

`keep` returns a `Bundle` (`earful.core.bundle.Bundle`): its `directory`, `manifest`,
`predicate`, the `minimal` and `original` cases, and `ledger(which)`.

`replay` returns an `earful.core.bundle.Replay`
([`search.md`](search.md#6-the-bundle-earfulbundle1), Replaying).

| Attribute | Meaning |
| --- | --- |
| `judged` | Every run was valid evidence and gave the rule's contract a pass or a fail |
| `reproduced` | Every run was judged and broke the rule |
| `clean` | Every run was judged and the rule's contract passed in each |
| `outcomes` | The contract's outcome in each run, `None` for a run that was not valid evidence |
| `others` | The other rules some run broke, as `CONTRACT/RULE` |
| `codes` | Why the rule's contract was not judged in some run, as codes ([`contracts.md`](contracts.md#5-verdicts)) |
| `broke` | How many runs broke the rule |
| `repeatable` | The reduced case gave the same ledger on every run. For a paired relation, the baseline must also repeat |
| `baseline_hashes` | The baseline ledger hashes for a paired replay, empty for a single-ledger replay |
| `identical` | That ledger is the one the bundle recorded |
| `scenario_changed` | Whether the scenario's module differs from when the bundle was kept. `None` if that is not known |
| `invalid` | Why a run was not valid evidence |
| `unverified` | The case files the manifest records no digest of |
| `framework` | The release it was replayed on |
| `session_scope` | The scripted session used for the replay, when identified by its ledger |

### `Tolerance`

The allowed drift for `cross_check`.

| Field | Default | Meaning |
| --- | --- | --- |
| `time_us` | `100000` | Time difference between corresponding events, measured from the first user audio |
| `words` | `1` | Difference in how many words an interrupted segment played |

### `CrossCheck` and `Comparison`

`cross_check` returns a `CrossCheck`: `agrees`, `unusable`, the `virtual` ledger, the
`real` ledgers, one `Comparison` per real-clock run in `comparisons` (with `agrees`,
`differences`, `largest_drift_us`, `verdicts`, `unusable`), the `tolerance`, and the
methods `lines()` and `to_json()`.

## Ledgers without a framework

```python
def check(events, *, expect=()) -> Report: ...
def read_ledger(path): ...
def write_ledger(events, path, *, normalized=False): ...
def ledger_hash(events) -> str: ...
```

`check` judges every contract (and any `Expectation`s in `expect`) against one ledger,
given as its list of events. An invalid run gives a report with no results. It raises
`PolicyError`, a `ValueError`, for a policy value its contract does not define.
`read_ledger` reads a ledger file, one event for each line. `write_ledger` writes one, and
`normalized=True` writes the form that is hashed. `ledger_hash` is the SHA-256 of that
form.

```python
from earful import check, read_ledger

report = check(read_ledger("booking.ledger.jsonl"))
print("\n".join(report.lines()))
```

`__version__` is the installed version of Earful.

## Adapter parts

### `ClockedSink`

LiveKit only. The simulated audio output of a run, and the playout witness: it consumes
the frames the session sends on the virtual clock and records what played. `Case.sink`
takes a subclass of it.

### `Ends`

Pipecat only. What a case's `pipeline` function is handed.

| Attribute | Meaning |
| --- | --- |
| `input` | Earful's input, which scripts the VAD |
| `stt` | The scripted speech-to-text |
| `llm` | The scripted model service, the one `bot` was handed |
| `tts` | The scripted voice |
| `output` | The clocked output |
| `context` | The `LLMContext` that `bot` returned |

## The `earful` command

```
earful [--version] COMMAND ...
```

A scenario is named `module:function` and is imported from the directory the command
runs in. [`testing.md`](testing.md#9-from-the-command-line) describes what each command
prints.

| Exit status | Meaning |
| --- | --- |
| 0 | Nothing broke, the replay did what `--expect` names, or the report was written |
| 1 | A contract rule broke, the replay did not do what `--expect` names, or a real-clock run did not agree |
| 2 | The command was refused. One line on standard error says why |
| 3 | No verdict |
| 4 | An internal error in Earful; the command prints the traceback on standard error |

### `earful init`

`earful init AGENT` reads a LiveKit agent class, a synchronous Pipecat bot factory,
or either framework's async entrypoint. Name the object as `module:target` or
`path/to/file.py:target`. Filenames may contain hyphens. Earful starts an entrypoint
on the virtual clock to discover its tools. For a LiveKit agent that supplies its own
providers, the generated test wraps the class in an `entrypoint=` session.

| Option | Meaning |
| --- | --- |
| `-o`, `--output FILE` | Write there. The default is `test_<agent>.py`, or `test_<function>.py` for a bot |
| `--write` | Name a durable write for the generated scenario. Repeat for additional writes. |

### `earful check`

`earful check LEDGER...` prints the verdicts for recorded ledgers. It needs no framework.

| Option | Meaning |
| --- | --- |
| `--json` | One JSON report for each ledger |
| `--measures` | Also print what each verdict measured |
| `--allow CONTRACT/RULE` | A rule that may break. Repeatable |
| `--require CONTRACT` | A contract each ledger must get a pass or a fail for. Repeatable |

### `earful run`

`earful run SCENARIO` runs a scenario once and prints its verdicts. A delay or fault the
case declares for a model call, utterance or write the run never reached is named on an
`unapplied` line of the result, and in the JSON under `unapplied`. A task or timer of the
application still running at the end is named on a `left running` line, and under
`pending`.

| Option | Meaning |
| --- | --- |
| `--case FILE` | Run a saved case (`earful.case/1`) |
| `--seed N` | The seed. Default 0, or the one the case holds: a different one is refused |
| `--ledger FILE` | Write the ledger there |
| `--json` | The report as JSON |
| `--allow CONTRACT/RULE` | A rule that may break. Repeatable |
| `--require CONTRACT` | A contract the run must get a pass or a fail for. Repeatable |

### `earful record`

`earful record SCENARIO` runs the scenario with a live model and writes its cassette.
Set `OPENAI_API_KEY` before invoking it. `OPENAI_BASE_URL` sets the default endpoint.

| Option | Meaning |
| --- | --- |
| `-o FILE`, `--output FILE` | Write the cassette to this path |
| `--model MODEL` | Model identifier. Default `gpt-4o-mini` |
| `--base-url URL` | OpenAI-compatible API base URL |
| `--api-key KEY` | API key for the live model endpoint (overrides `OPENAI_API_KEY`) |
| `--seed N` | Scenario seed. Default 0 |

### `earful search`

`earful search SCENARIO` searches a scenario.

| Option | Meaning |
| --- | --- |
| `--case FILE` | Search from a saved case |
| `--seed N` | The seed. Default 0, or the one the case holds: a different one is refused |
| `--variables A,B` | The kinds of time to move, or `none` |
| `--faults A,B` | The faults to add, or `none` |
| `--fault-profile PROFILE` | Named fault set: `backend` (default), `providers`, `lifecycle`, or `all` |
| `--metamorphic` | Also run zero-config metamorphic sweeps (`noise-invariance`, `retry-idempotency`) |
| `--pairs` | Also try two changes at once |
| `--profiles N` | Seeded provider-timing profiles |
| `--random N` | Seeded multi-fault and timing samples. Default 0 |
| `--quick` | Place at exact transitions, skip word ends and try all single faults |
| `--thorough` | Enable pairs and use five offsets at word ends |
| `--no-words` | The end of a played word is not a boundary |
| `--max-runs N` | Stop after N runs. A search cut short exits 3 unless a rule broke |
| `--wait-ms MS` | How long the caller of a faulted write waits. Default 1000 |
| `--stretch-ms MS` | How long `--pairs` or `--thorough` makes a slow write or generation. Default 1500 |
| `--delay-limit-ms MS` | The longest a delay or a wait is made. Default 10000 |
| `--no-windows` | Do not measure how wide each failure is |
| `--keep CONTRACT/RULE` | Reduce a case that breaks the rule and write it as a bundle. Needs `--out`. Repeatable |
| `--out DIR` | Where bundles go |
| `--workers N` | Worker processes. The default is one for each processor, or what `EARFUL_WORKERS` says. 0 searches in the command's own process |
| `--json` | The whole result as JSON |
| `--allow CONTRACT/RULE` | A rule that may break. Repeatable |
| `--require CONTRACT` | A contract the case as given must get a pass or a fail for. Repeatable |

### `earful replay`

`earful replay BUNDLE_DIR` checks a bundle and runs its reduced case again.

| Option | Meaning |
| --- | --- |
| `--repeats N` | How many runs. Default 3 |
| `--expect reproduced` or `clean` | Exit 1 unless the rule still breaks, or no longer does |
| `--json` | The outcome as JSON |

### `earful crosscheck`

`earful crosscheck SCENARIO` or `BUNDLE_DIR` runs a case on the virtual clock and on the
real one.

| Option | Meaning |
| --- | --- |
| `--case FILE` | Run a saved case |
| `--seed N` | The seed. Default 0, or the one the case holds: a different one is refused |
| `--runs N` | Real-clock runs. Default 3 |
| `--tolerance-ms MS` | How far an event may be from its virtual time. Default 100 |
| `--words N` | Words a segment that was cut short may differ by. Default 1 |
| `--out DIR` | Write every run's ledger there |
| `--json` | The result as JSON |

### `earful diff`

`earful diff SCENARIO SCENARIO_B` searches two scenarios for behavioral divergence,
`earful diff LEDGER_A LEDGER_B` compares two recorded ledgers, and
`earful diff SCENARIO --env-a PYTHON --env-b PYTHON` compares one scenario across two
Python environments (such as two framework releases).

| Option | Meaning |
| --- | --- |
| `--env-a PYTHON` | First Python interpreter for a cross-environment diff |
| `--env-b PYTHON` | Second Python interpreter for a cross-environment diff |
| `--case FILE` | Start from a saved case (`earful.case/1`) |
| `--seed N` | Seed of the runs. Default 0 |
| `--aspects A,B` | Aspects to compare: `effects` (default), `spoken`, `liveness`, `verdicts`, `memory` |
| `--variables A,B` | Kinds of time to search, or `none` |
| `--faults A,B` | Faults to inject during search. Default `none`, or `--fault-profile` |
| `--fault-profile PROFILE` | Named fault set: `backend`, `providers`, `lifecycle`, or `all` |
| `--max-runs N` | Maximum runs per side |
| `--random N` | Append N seeded combinations of faults and timing changes |
| `--workers N` | For two scenarios, 0 runs in-process and a positive N starts that many workers. With two interpreters, each gets N persistent workers, or one each when N is omitted or 0 |
| `--no-shrink` | Do not shrink a discovered divergence |
| `--json` | The result as JSON |

### `earful report`

`earful report LEDGER` or `BUNDLE_DIR` draws a run as one HTML page, or writes it out as
text ([`report.md`](report.md)). It needs no framework.

| Option | Meaning |
| --- | --- |
| `--which minimal` or `original` | For a bundle: the reduced case or the one first found. Default `minimal` |
| `-o`, `--output FILE` | Write there. The default is standard output |
| `--format html` or `text` | The default is HTML for a file named `.html` and text otherwise |

## The pytest plugin

Installing Earful registers the plugin. It adds the `earful` fixture (an `Earful`
instance, also exported from `earful` and `earful.pytest_plugin` for type annotations)
and three options ([`testing.md`](testing.md#8-with-pytest)).

| Option | Meaning |
| --- | --- |
| `--earful-out DIR` | Where the evidence of failing tests is written. Default `.earful`, under pytest's root directory |
| `--earful-preset PRESET` | Default search preset, `standard`, `quick` or `thorough`. A test can override it with `preset=` |
| `--earful-workers N` | Worker processes for a search that names no number. 0 runs it in the test's process. Default `auto` |

The fixture chooses the adapter from the scenario it is given.

```python
class Earful:
    def run(self, scenario, *, data=None, seed=None): ...
    def explore(
        self,
        scenario,
        *,
        data=None,
        seed=None,
        workers=None,
        variables=None,
        faults=None,
        fault_profile=None,
        pairs=False,
        profiles=0,
        random=0,
        speeches=None,
        moments=None,
        words=True,
        max_runs=None,
        planned=None,
        delay_limit_us=None,
        wait_us=None,
        stretch_us=None,
        expect=(),
        metamorphic=False,
        preset=None,
    ): ...
    def record(self, scenario, output=None, *, model="gpt-4o-mini", base_url=None,
               api_key=None, completer=None, claims=None, seed=None): ...
    def metamorphic(self, scenario, *, data=None, seed=None,
                    relations=("noise-invariance", "retry-idempotency"),
                    shrink=True, max_runs=None, wait_us=1000000): ...
    def diff(self, scenario_a, scenario_b, *, data=None, seed=None, aspects=("effects",),
             variables=None, faults=(), fault_profile=None, max_runs=None, shrink=True,
             random=0, workers=None): ...
    def cross_check(self, scenario, *, data=None, seed=None, runs=3, tolerance=None): ...
    def keep(self, found, rule, directory=None, *, repeats=3): ...
    def replay(self, directory, *, repeats=3): ...
```

Each takes what the adapter's function of that name takes and returns what it returns.
`explore` without `variables` or `faults` uses the adapter's defaults. Without `workers`
it uses the number `--earful-workers` gives, or the adapter's default, and searches in the
test's process when pytest-xdist has spread the test run over the processors. `keep`
without a directory writes the bundle under the test's evidence directory. When the test fails, the fixture writes the ledger and the report of each run
and of each broken rule's example there. A failed metamorphic check writes the reduced
case (or the first failing case) with its ledger and report. A diverging diff writes the
shared case and separate ledgers and reports for the two implementations.
