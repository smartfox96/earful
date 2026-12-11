# Ledger

Schema: **`earful.ledger/2`**.

A ledger is the complete record of one run. It is the only input to the checker
(`docs/contracts.md`), so anything a contract needs must be in it. One JSON object per
line, append-only, in the order events happened.

The shape of every event is defined by a JSON Schema (draft 2020-12) shipped with the
package: [`src/earful/core/schemas/earful.ledger-2.schema.json`](../src/earful/core/schemas/earful.ledger-2.schema.json).
That file is normative. Any JSON Schema validator, in any language, can check a ledger
line against it. This document explains the events and lists the rules that span lines,
which a per-line schema cannot express; `earful.core.schema.validate` applies both. A test
keeps this document and the schema in step.

## Envelope

```json
{"schema": "earful.ledger/2", "run": "run-5f0c2a9be41d7c03", "seq": 17, "t_us": 3300000, "source": "sink", "kind": "playout.started", "data": {...}}
```

| Field | Meaning |
| --- | --- |
| `schema` | Always `earful.ledger/2` |
| `schema_minor` | Additive revision within major version 2; absent means 0. The same throughout a run |
| `run` | Identifies the run. A digest of the data of `run.start`, so two runs share it exactly when they declare the same case, seed, framework release, witnesses, clock, scenario and contract policy. What then happened is identified by the ledger hash |
| `seq` | Position in the ledger, from 0. The total order of the run: "before" means lower `seq` |
| `t_us` | Virtual time in integer microseconds. Never decreases |
| `source` | The witness that observed the event: `world`, `llm`, `sink`, `backend`, `application`, `framework` or `harness`. `docs/contracts.md` section 2 says which may decide a verdict |
| `kind` | What happened. Earful-owned kinds are listed below; `fw.*` kinds are the framework's own events |
| `data` | The event's fields. Required fields and their types are checked; unknown optional fields are retained and ignored |

Each event is a snapshot taken when it is recorded. Nothing a tool or provider does to its
own objects afterwards changes the ledger, and data that JSON cannot hold is refused at
the point it is recorded. Nothing can be appended after `run.end`.

Optional metadata may be added without changing `/2`. Readers ignore unknown fields;
hashes include them. Required fields, known types, event kinds and the rules below stay
checked. A change to what a run executes or a contract means needs a new major version.
Unknown adapter settings and contract policy values are refused.

## Time

Time in Earful is an integer count of microseconds. Scenario authors write seconds;
Earful converts once and does all of its own arithmetic in integers: the clock, the
scripted providers, the sink and the ledger. A float appears only where a framework API
requires one, as a single division of an exact integer. A scripted speech that has lasted
500 000 µs is therefore reported to the framework as exactly 0.5 s, so a framework
threshold is decided by the scripted times and accumulated rounding cannot change the
result.

The virtual clock moves in 1 µs ticks. Timers due within the same microsecond fire in the
order they were scheduled. Time starts at 0 when the run's event loop starts.

Scenario times (speech start and end) are offsets from the **origin**: when the call
begins and the scripted user's clock starts, recorded as `user.origin`. The absolute time
of a speech boundary is `t_us` of `user.origin` plus its offset. Every VAD and recognizer
stream of a run counts from that one origin, including those an agent or task opens later.
On LiveKit the scripted user's microphone sends a frame every 50 ms, at 24 kHz, from the
start of the session until the user hangs up or the session closes, as LiveKit's room
input does by default. A frame is voiced while a speech lasts and silent otherwise. While
the application has audio input off (`session.input.set_audio_enabled(False)`) no frame
reaches the session, as with LiveKit's room input, and a VAD stream reports nothing while
no audio reaches it.

Fields inside `data` that end in `_us` are microseconds too: absolute virtual time when
they name an instant (`words_completed_us`, `started_us`), a duration otherwise
(`ttft_us`, `played_us`).

Audio is counted in whole samples. A sample is consumed once it has played in full, so a
playout position between two samples rounds down, and a word's completion time is the
first microsecond at which its last sample has played.

## Identifiers

All are deterministic: the same run gives the same identifiers.

| Identifier | Assigned by | Scope |
| --- | --- | --- |
| `run` | Digest of `run.start` | One run |
| `speech` | Scenario order, from 0 | One scripted user utterance |
| `call` | Scripted model, from 1 | One model call; its request, its response and the reply it produced |
| `handle` | LiveKit speech handle witness, from 1 | One framework speech handle across its model calls and synthesized parts |
| `utterance` | Scripted TTS, from 1 | One synthesized text |
| stamp | Scripted TTS, from 1 | One synthesized word. Any three samples of that word's audio in a row name it |
| `segment` | Sink, from 1, at a segment's first frame | One playout segment, audible or not |
| `tool` | Tool witness, from 1 | One invocation of a witnessed tool |
| `call_id` | The model | Links a tool invocation to the model's tool call and to the framework's chat items |
| `request` | Backend, from 1 | One write request |
| `receipt` | Backend | One committed effect |
| `intent` | Scenario | One logical action |

Framework identifiers (chat item and speech ids) are random. Normalization replaces them
with ordinals, and replaces nothing else; see Hashing.

## Event kinds

### harness

| Kind | Fields |
| --- | --- |
| `run.start` | `case`, `seed`, `framework` (`name`, `version`, optional `support`), `witnesses` (the parts of Earful that recorded this run), `clock` (`virtual`, or `real` for a control run), `scenario` (below), `contracts` (contract id to policy values; a contract that is absent uses its defaults). HTTP cases with an intent retirement also record `aiohttp_eager_writes`, which says whether aiohttp starts its write task immediately on the recording runtime. Always the first event |
| `history.final` | `read_from`, `items` (context items, below): the framework's chat history, read back once the framework has ended. Framework state, usable only as a judged record |
| `run.end` | `stamp_errors`, `executor_calls`, `underruns`, `harness_errors`, `framework_warnings`. Optional: `closed` (`t_us`, `reason`), when the framework ended the conversation on its own before Earful asked it to, with the reason it gave; `pending`, the application's tasks and timers still running at the end, each as `task` or `timer` and its qualified name; `unapplied`, each delay or fault the header declares for an occurrence the run never reached; `stalled`, true when the run did not settle within the drain timeout; `stalled_reason`, diagnostic note describing what remained active when the run stalled. Always the last event. See Validity |

`witnesses` lists the Earful witnesses that recorded the run (`user`, `voice`, `model`,
`memory`, `tools`, `sink`, `backend`, `application`, `framework`). A reader refuses a
ledger that names a witness it does not know.

`scenario` holds what the test author declared:

| Field | Contents |
| --- | --- |
| `speeches` | Per speech: `speech`, `start_us`, `end_us` (offsets from the origin), `transcript` (empty for noise), `stt_delay_us`, `expects_reply`, `backchannel`, `retires` (intents it corrects or cancels) |
| `hangup_us` | When the user hangs up, as an offset from the origin. Null when the user stays to the end of the scenario |
| `intents` | Per intent: `intent`, `tools`, `authorized` (durable effects allowed) |
| `witnessed_tools` | The names of the function tools of the agent the run starts with. The tool witness records every call of each, so a call to one of them that leaves no `tool.called` was never made |
| `history` | The items the agent's context holds before the run, in order, as context items (below) with `id` null, since the framework's identifiers are random and the header is not normalized. On LiveKit the starting agent's `chat_ctx`, on Pipecat the messages of the context `bot` returns. Absent when there are none. The contracts leave these items out of every context and of the final history they read (`docs/contracts.md`, section 4) |
| `effects` | Tools that stand for one durable write. Per tool: `tool`, `intent`, optional `replaces_body` (false for `Effect(target=...)` or `Effect(run_body=True)` where the real tool body ran), and optional `target`. Absent when there are none |
| `context_policy` | Optional declared `ContextPolicy` settings for M1 and M2: `window` (`all` or `sliding`), `min_kept_turns`, `allow_system_injections`, `allow_synthetic_turns`, `allow_synthetic_tools`, `redact_patterns`, `compact_tool_outputs`, and `handoff` (`inherit` or `fresh_allowed`). Absent when defaults apply |
| `substituted` | Optional mapping from substituted provider role to description when running an unmodified `entrypoint` (for example `stt`, `llm`, `tts`, `vad`, `turn_detection`, `realtime_model`, `realtime_llm`). Absent in direct `agent`/`bot` mode |
| `session` | The framework options the contracts depend on: `min_interruption_duration_us`, `false_interruption_timeout_us`, `min_endpointing_delay_us`, `max_endpointing_delay_us`, `turn_end_delay_us` (how long after a speech ends the framework ends the user's turn, when no speech follows), `turn_detection`, and `extra_options` (any further options, by name, with their values) |
| `delays` | Provider delays the scenario declares, each in place of what its code would ask for. Per delay: `of` (`llm.ttft`, `llm.duration`, `tts.ttfb` or `backend.latency`), `nth` (which model call, utterance or backend request, from 1) and `us`. Empty when the scenario declares none |
| `faults` | Faults the scenario declares, each for one occurrence. Per fault: `of` (backend faults `backend.error`, `backend.timeout`, `backend.drop`, `backend.stall`, `backend.applied_then_error`; provider faults `stt.trailing_interim`, `stt.revise`, `llm.stall`, `llm.cancelled_stream`, `llm.tool_only`, `tts.drop_word_events`, `tts.burst`, `tts.stall`, `tts.reconnect_delay`, `http.connection_reset`, `http.connection_aborted`, `http.connection_refused`, `turn.early_eou`, `turn.late_eou`; lifecycle faults `user.mid_speech_hangup`, `client.duplicate_write`, `session.close_with_write_pending`), `nth` (which occurrence, from 1), `us` (timing parameter in microseconds; null for `backend.error`, `backend.applied_then_error`, `backend.stall`, `llm.tool_only`, `tts.burst`, and `http.connection_refused`; optional for `http.connection_reset`, `llm.cancelled_stream`, `tts.drop_word_events`, `user.mid_speech_hangup`, `client.duplicate_write` and `session.close_with_write_pending`; required for all other kinds including `http.connection_aborted`), and optional `applied` (boolean for `backend.stall`). Empty when the scenario declares none |
| `providers` | `vad` (`min_speech_us`, `min_silence_us`), `tts` (`seconds_per_letter_us`, `ttfb_us`, optional `chunk_interval_us`, and on Pipecat `word_timestamps`: whether the voice tells the framework when each word starts), `sink` (`can_pause`), `backend` (`mode`: `plain` or `keyed`) |

The four `session` times are declared by the scenario and cannot be set any other way.
After constructing the session, the harness reads the same options back from it; a
difference is a harness error and the run is invalid. The header therefore states what
the framework was configured with.

The names are those of livekit-agents. The Pipecat adapter writes what plays the same
part in a Pipecat pipeline:

| Field | On Pipecat |
| --- | --- |
| `min_interruption_duration_us` | The VAD's `start_secs`: a turn starts, and interrupts the bot, when the VAD reports speech |
| `false_interruption_timeout_us` | Null. Pipecat does not resume a reply it has cut |
| `min_endpointing_delay_us` | `user_speech_timeout` of the turn-stop strategy, counted from the VAD's report that speech ended |
| `max_endpointing_delay_us` | `user_turn_stop_timeout` of the user aggregator |
| `providers.vad.min_speech_us`, `min_silence_us` | The VAD's `start_secs` and `stop_secs` |
| `providers.sink.can_pause` | False. Pipecat's output has no pause |

`turn_end_delay_us` is where the two frameworks differ. livekit-agents counts the
endpointing delay from the end of the speech, beside the VAD's silence, so a turn ends
after the longer of the two. Pipecat counts its timeout from the VAD's report, so a turn
ends after `min_silence_us` plus `min_endpointing_delay_us`. A search aims at the end of
a turn with this field. A ledger without it is read as livekit-agents'.

Scripted speeches may be as close together as an author likes, short of overlapping. A
VAD reports the end of speech only after `min_silence_us` of silence, so speech that
resumes sooner is one **segment** to it, and the scripted VAD reports it as one: a start
when the first speech of the segment begins, an end after the last. While the segment
lasts it tells the framework the user has been speaking since the segment began, pauses
included. The recognizer still delivers one transcript per speech. Which speeches make a
segment follows from the header alone: the speeches and `min_silence_us`.

The scripted VAD reports what the Silero plugin reports for a detector that is never
wrong. From a segment's start to its end it reports every `min_speech_us`, with `speaking`
set. The speech duration it reports keeps growing until it reports the end,
`min_silence_us` after the last speech stopped. A framework that interrupts at a minimum
speech duration can therefore interrupt for a speech shorter than that. The end report
carries the segment's true length.

A declared delay takes the place of what the scenario's code asks for, where it is
applied: `llm.response` records the `ttft_us` and `duration_us` the model call had,
`tts.synthesized` the `ttfb_us` of that utterance, and `effect.requested` the `latency_us`
of that write, whether declared or chosen by the code. The header states which were
declared, so two runs that differ only in a declared delay have different run ids.

A scenario that declares `hangup_us` ends there. At that time the harness records
`user.hangup` and closes the session with its public `aclose`, which is what a
participant's disconnect does in livekit-agents. Writes already requested still have
their outcome, and the final history is read after the session has closed. No speech may
end after the hangup.

The ledger names the framework release because verdicts are interpreted against it. It
does not name the Python version or the platform: those do not change what a run means,
and a ledger must hash the same on every machine. They belong to a run's manifest.

### world: the scripted user

| Kind | Fields | When |
| --- | --- | --- |
| `user.origin` | `by` (`microphone` on LiveKit, `pipeline` on Pipecat) | The scripted user's clock starts: the call begins. Once per run |
| `user.vad_start` | `speech` | The scripted VAD reports speech to the framework: the true start of a segment's first speech, which `speech` names, plus `min_speech_us` |
| `user.vad_end` | `speech` | The scripted VAD reports silence: the true end of a segment's last speech, which `speech` names, plus `min_silence_us` |
| `user.transcript_interim` | `speech`, `text` | The scripted realtime server delivers a progressive interim user transcript before the final transcript |
| `user.transcript_final` | `speech`, `text` | The scripted STT delivers the final transcript: true end plus `stt_delay_us`. Only a recognizer stream that the voice of the speech's end reached delivers it. A speech no stream heard has none, as when the framework keeps the user's audio from its recognizer or a Pipecat STT service is muted. A transcript goes to every stream that heard it |
| `user.hangup` | none | The user leaves: the origin plus `hangup_us`. At most once per run |

### world: synthesis and tools

| Kind | Fields | When |
| --- | --- | --- |
| `tts.synthesized` | `utterance`, `call`, `part`, `handle`, `text`, `stamps` (one per word), `word_samples` (one per word), `sample_rate`, `ttfb_us`, `started_us`. Optional: `agent`, `supplied_audio` | One utterance is finalized at input flush/end or cancellation |
| `tool.called` | `tool`, `name`, `call_id`, `arguments` (by parameter name) | A witnessed tool starts |
| `tool.returned` | `tool`, `name`, `output`, `text`, `expects_reply`, `handoff` | It returns |
| `tool.raised` | `tool`, `name`, `error` (exception type), `message`, `expects_reply` | It raises |
| `tool.cancelled` | `tool`, `name` | It is cancelled |
| `provider.fault_injected` | `of`, `nth`, `us`, `detail` | A declared provider fault fired during the run |

The scripted voice gives each word audio in proportion to its letters (`word_samples`):
"I" is short and "reservation" is long, as in speech. A framework that estimates what was
spoken from the text is then measured against a voice shaped like a real one.

LLM text chunks arrive on integer deadlines across `[ttft_us, duration_us]`. Tool calls
arrive at `duration_us`. The voice accepts complete words while text is still arriving
and releases PCM after `ttfb_us` from the first complete word (`started_us`, an absolute
time). An unfinished trailing word waits for more text or an input flush. Cancellation
drops that fragment and finalizes the words already synthesized.

`tts.synthesized` records explicit lineage instead of matching synthesized text back to
replies. `call` is the model call whose reply this utterance voices, or null for text the
application spoke directly (such as a greeting, a `session.say`, a `TTSSpeakFrame`, or a
filler). `part` is the 0-indexed part within that reply (0 for direct spoken utterances,
incrementing when a reply is voiced in multiple parts). `handle` is the speech handle
ordinal on LiveKit, or null otherwise. Optional `agent` records the active agent instance
label for direct spoken utterances (`call` is null) when voiced through an agent's voice
node.

There is one utterance per nonempty TTS input segment, and each `(call, part)` pair is
synthesized at most once. On Pipecat a model reply is one utterance, whatever the number
of audio contexts it is spoken in, and `ttfb_us` is waited once, before its first audio.
Its metadata can follow `playout.started`: the final word list is unknown at the first
frame, and the ledger never rewrites it. The validator resolves these references after
reading the complete ledger and rejects playout earlier than `started_us + ttfb_us`.

Tools are witnessed without changing the agent. The harness replaces each function tool
of the agent it is given with a recording copy, through the agent's public `tools` and
`update_tools`. The same witness wraps session tools and the tools of an agent handed to
`session.update_agent` during the run. Each `tool.called` is followed by at most one of
the other three.

A tool can stand for one durable write. The scenario declares it by tool name
(`Case.effects`), or the tool's definition does (`earful.livekit.tools.effect_tool`); the
scenario's declaration is used where both exist. A call of such a tool is recorded like
any other, and in place of the tool's body the witness makes the write: `payload` is the
call's arguments unless the declaration maps them, and the tool returns the receipt
unless the declaration maps that. With `Effect(target=...)` or `Effect(run_body=True)`,
the real tool body runs and the header records `"replaces_body": false` (and `"target"`
when set). The header lists declared effects in `effects`, and any effect declared for a
tool never seen during the run is reported in `run.end`'s `unapplied`.

A tool still running when the scenario is over is cut off by the harness, after the final
history has been read, and recorded as `tool.cancelled`. A tool that never returns
therefore cannot hang a run, and the ledger shows that it never finished.

A tool's result is recorded twice. `output` is the returned value itself, as JSON. `text`
is that value as the framework presents it to the model (for livekit-agents, `str(value)`,
and the empty string for a tool that returns nothing). Earful computes it from the value
the tool returned and never reads it from the framework. A contract compares what the
model was shown with `text`. A value JSON cannot hold, such as an object, is
recorded as `{"unrepresentable": "<type name>"}` and its `text` is null: its default text
form would put a memory address in the ledger.

`handoff` is true when the tool returned an agent for the session to hand over to, and
absent otherwise. livekit-agents takes the agent out of what the tool returned and shows
the model the rest: `text` is the empty string for an agent alone and the text of the one
value beside it otherwise. `output` still records the agent as unrepresentable. A tuple
with no agent in it is shown as a list. A tool that returns several agents hands over to
none of them, and its `text` is null.

`expects_reply` says whether the outcome asks the framework to give the model another
call. It is false when the tool asked for silence: in livekit-agents, by returning nothing,
returning only an agent, or raising `StopResponse`. The progress contract does not wait
for a reply that was not asked for.

`provider.fault_injected` records each declared provider or lifecycle fault as it fires:
`of` names the fault (`stt.trailing_interim`, `stt.revise`, `llm.stall`,
`llm.cancelled_stream`, `llm.tool_only`, `tts.drop_word_events`, `tts.burst`, `tts.stall`,
`tts.reconnect_delay`, `http.connection_reset`, `turn.early_eou`, `turn.late_eou`, `user.mid_speech_hangup`,
`client.duplicate_write`, `session.close_with_write_pending`), `nth` is the occurrence
number, `us` is its timing parameter in microseconds (or null), and `detail` holds an
optional diagnostic note.

### llm: the scripted model

| Kind | Fields | When |
| --- | --- | --- |
| `llm.request` | `call`, `handle`, `step`, `agent`, `items`. Optional: `side`, `requested_seq` | The framework asks for a completion. `items` is the context exactly as presented, in order |
| `llm.response` | `call`, `text`, `tool_calls`, `claims`, `ttft_us`, `duration_us`. Optional: `usage` (`input_tokens`, `output_tokens`) | The model decides its answer, before streaming it |
| `memory.committed` | `item` | An assistant message committed to conversation memory through the framework's public commit hook |
| `realtime.truncated` | `item_id`, `audio_end_ms`, `call`, `utterance` | A realtime speech-to-speech session truncated an interrupted assistant item |

On `llm.request`, `handle` is the speech handle ordinal this call serves (from 1, or null
outside a speech handle), `step` is the step within that handle (from 1, set whenever
`handle` is set), and `agent` is the active agent instance label (class name for the first
instance, suffixed `#2`, `#3`, ... for distinct instances of the same class, or null when no
agent is active). When absent, `side` is false; `side: true` marks an out-of-band model call
outside the session's conversation reply pipeline (such as a helper call on a scratch
context). `requested_seq`, when present, records the ledger sequence number at which the
serving speech handle was created during an in-flight tool call.

Each entry of `tool_calls` has `name`, `arguments` (the argument text exactly as the model
produced it) and `call_id`.

`claims` lists spans of the reply that tell the user an intent succeeded: `intent`,
`first_word`, `last_word` (0-based, inclusive).

`memory.committed` records assistant messages committed to conversation memory with the
same message shape as `llm.request` and `history.final`, so M1 can check what the
framework committed even when no subsequent model call reads it back.

`realtime.truncated` records truncation instructions sent to a realtime speech-to-speech
model on interruption: `item_id` is the server item id, `audio_end_ms` is the millisecond
truncation offset the framework sent, and `call` and `utterance` identify the model call
and synthesized utterance being truncated (or null when unresolved).

**Context items.** `llm.request`, `history.final` and `memory.committed` carry the same
item shape, reduced to the fields contracts use. Every item has `type` and `id`.

| `type` | Further fields |
| --- | --- |
| `message` | `role`, `text`, `interrupted`; on assistant messages in a context or history, `parts`; on user messages, `speeches`; optional `context_op` when marked via `mark_context` |
| `function_call` | `name`, `arguments`, `call_id` |
| `function_call_output` | `name`, `output`, `call_id`, `is_error` |
| anything else | none. Framework bookkeeping, such as a handoff marker |

On assistant messages, `parts` lists the spans of `text` and what was said in each, in
order: each entry has `call` (the model call whose reply this is, or null), `utterance`
(the utterance of a text the application spoke directly, or null for a model reply),
`from` (first character index, from 0), and `to` (one past the last character). Empty when
nothing said in the run is in the message.

On user messages, `speeches` lists the scripted `speech` indices whose final transcripts
the message holds, in order. Empty when it holds none.

### sink: commands received

| Kind | Fields | When |
| --- | --- | --- |
| `sink.pause` | `segment` | The framework asks the output to pause, and the output was not already asked to |
| `sink.resume` | `segment` | The framework asks it to resume, and it had last been asked to pause |
| `sink.clear` | `segment` | The framework asks it to discard buffered audio |
| `sink.flush` | `segment` | The framework marks the end of a segment's audio |

`segment` is null when no segment has audio.

Pause belongs to the output as a whole, as in livekit-agents' room output. Once
paused, the output plays nothing, including a segment that arrives later, until it is
resumed; clearing a segment does not resume it. The framework repeats pause on every VAD
update. Because pausing a paused output changes nothing, only changes of the requested
state are recorded, and no information is lost.

### sink: what playout did

| Kind | Fields | When |
| --- | --- | --- |
| `playout.started` | `segment`, `utterance` | A segment becomes audible |
| `playout.paused` | `segment`, `played_us` | An audible segment stops on a pause or when its streaming buffer empties |
| `playout.resumed` | `segment`, `played_us` | It becomes audible again |
| `playout.finished` | `segment`, `interrupted`, `audible`, `utterances`, `position_us`, `pushed_us`, `words_played`, `words_completed_us`, `word_cut`, `word_cut_samples`, `text_played` | A segment ends, played out or cleared |

`words_played` are the stamps whose every sample was consumed, and `words_completed_us`
the instant each one's last sample was consumed. `word_cut` is the stamp the playout
position stopped inside, if any, and `word_cut_samples` how many of its samples played.
`audible` is false for a segment cleared before it ever started; such a segment has no
`playout.started`.

### backend

| Kind | Fields | When |
| --- | --- | --- |
| `http.requested` | `request`, `method`, `url`, `intent`, `tool`, `client`, `connection`, `retry_of` | A request matched a declared route, recorded when its last byte reached the server. HTTP request ordinals count from 1 independently of backend writes. Read-only routes use a null intent. Calls outside a witnessed tool use a null tool. Setup requests appear just after `run.start`. `client` names the client library and release; `connection` the connection that carried it; `retry_of`, when present, the request the server closed without an answer in the same instant that this one repeats: the client library's retry |
| `http.client_closed` | `request` | The client closed the connection while the request was waiting for its answer, at the instant the server saw it. A write the server had read is not undone |
| `effect.requested` | `request`, `intent`, `key`, `payload`, `tool`, `latency_us`, `http` | A tool asks for a write. `tool` is the witnessed invocation that asked, if any. `http`, when present, is the HTTP request that made it |
| `effect.committed` | `request`, `intent`, `key`, `receipt`, `count_for_intent` | The write becomes durable |
| `effect.deduplicated` | `request`, `intent`, `key`, `receipt` | In `keyed` mode, the key already committed; the original receipt is returned |
| `effect.failed` | `request`, `intent`, `key` | The backend rejected the write. Nothing was committed and the caller was told |
| `effect.timed_out` | `request`, `intent`, `key`, `after_us` | The caller stopped waiting, `after_us` after it asked |

A write reaches the backend from code the agent runs: `earful.core.backend.effect`,
called where the real service would make the write durable, usually by the stand-in the
test gives the agent for that service. The agent is built as it is built anywhere and is
handed no backend. A tool declared as an effect (above) makes the same call.

A keyed backend decides whether a key is a repeat at the moment the write would become
durable. Two overlapping writes with one key therefore commit once.

Once a write is requested its outcome is the backend's. It is decided `latency_us` after
the request, by the write's latency and its fault, whatever happens to the caller in the
meantime. A tool that is cancelled while it waits has still written.

`effect.committed`, `effect.deduplicated` and `effect.failed` are outcomes: a request has
at most one. `effect.timed_out` says what the caller was told and is separate from the
outcome. A request can have both a commit and a timeout, in either order. A request with a
timeout and no outcome was lost, or had not committed when the scenario ended.

### application

| Kind | Fields | When |
| --- | --- | --- |
| `app.raised` | `where`, `error`, `message`, optional `mark` | An exception escaped outside a witnessed tool, recorded once after cleanup |
| `app.config_changed` | `what`, `session` | The application changed session configuration at runtime (for example via `session.update_options`) |

On `app.raised`, `where` names the hook, handler, task or thread the exception escaped from,
`error` is the exception type name (or null if unavailable), `message` is its message text,
and optional `mark` is set when Earful raised the exception on purpose (`refused`,
`backend_fault`, `provider_fault`, `script_missing`, `contract_failure`, or `harness_limit`).
On `app.config_changed`, `what` is `"options"` and `session` holds the changed session option
values (`min_endpointing_delay_us`, `max_endpointing_delay_us`,
`min_interruption_duration_us`, `false_interruption_timeout_us`, `allow_interruptions`,
`preemptive_generation`), which the checker resolves by time.

### framework

`fw.*` events are the framework's public events, recorded as explanation. Their fields are
adapter-defined, and they never decide a verdict.

## Rules that span events

`validate` applies the JSON Schema to every line and then checks:

- the ledger begins with its only `run.start`, contains one `history.final` and ends with its only `run.end`;
- `seq` counts from 0 without gaps, and `t_us` never decreases;
- every event carries the same `run`, and it is the digest of `run.start`. Editing the
  header of a recorded ledger is detected;
- `witnesses` names only witnesses this reader knows;
- speeches are numbered in order, end no earlier than they start and do not overlap, and
  scripted-user events name a declared speech, come after the origin, and occur at most
  once per speech; a VAD report names the first or the last speech of a segment;
- a hangup is recorded at most once, only if the scenario declares one, and no declared
  speech ends after it. On the virtual clock it is at the declared time after the origin,
  to the microsecond;
- every intent named by a write, a claim or a speech's `retires` is declared, once. A
  misspelt intent is an error, so it cannot leave a contract with nothing to check;
- a tool listed in `effects` is listed once, is one of `witnessed_tools`, and is among the
  tools of the intent it names;
- each model call is requested once and answered once; `handle` and `step` on `llm.request`
  are set together; a claim fits inside its reply; no two tool calls share a call id. An
  invocation with a call id names one of those calls;
- each `tts.synthesized` has `started_us <= t_us`; when `call` is set, that call has
  answered and `(call, part)` is unique; when `call` is null, `part` is 0; there is one
  stamp and one sample count per word, and no utterance number or stamp is used twice;
- each tool invocation and each backend request has at most one outcome, a caller gives
  up on a request at most once, every backend event carries its request's intent, and a
  deduplication names a receipt that was committed. Each commit creates a distinct receipt;
- segments start at most once and finish at most once, pause only while playing and
  resume only while paused, `audible` matches whether the segment started, and every
  played word has a distinct stamp in the segment and a completion time, in order and no later than the event;
- a segment names only utterances that were synthesized, and every word it played or cut
  belongs to one of them; playout cannot precede `started_us + ttfb_us`;
- every `realtime.truncated` naming a `call` or `utterance` references one that was
  requested or synthesized;
- every context item in `llm.request`, `memory.committed` and `history.final` has valid
  lineage: each `parts` entry names either a `call` that answered or an `utterance` that
  was synthesized (never both or neither), with non-overlapping `[from, to]` bounds inside
  `text` in order, and each `speeches` entry names a speech whose final transcript was
  delivered.

## Validity

A run produces verdicts only if it is valid. `earful.core.schema.validity` is the single
definition; it reads only the ledger and returns every reason a run is not valid:

- the ledger does not validate;
- `clock` is not `virtual`;
- `stamp_errors` is not zero: audio reached the sink altered. A sample names no word that
  was synthesized, the audio is at another sample rate than the voice's, a word other
  than the last one written arrived with part of its audio missing, or a word arrived
  with more audio than it has, which only a repeat gives;
- `executor_calls` is not zero: work left the virtual clock for a thread;
- `underruns` is not zero: playout ran ahead of the audio it had been given, so word
  times are unreliable. On Pipecat it is always zero: the output plays each write from
  its arrival, a gap between two writes is silence, and the word times include it;
- `harness_errors` is not empty: Earful's own simulation or recording failed, or the run
  did not stay on the virtual clock. Examples: a recording handler raised, a declared
  session option differs from the one the session holds, a scripted claim does not fit
  its reply, the scripted model called a tool the agent does not offer or gave it an
  argument it does not take, a tool started a thread or waited on a socket
  (`work left the virtual clock (threads started: 1)`). What counts as leaving the clock
  is listed in `docs/compatibility.md`, The virtual clock.

`framework_warnings` is recorded but does not invalidate a run: a warning is the
framework describing its own behaviour, and the contracts judge that behaviour from the
ledger. On LiveKit it counts every warning livekit-agents logs, whatever level the
application sets on its loggers, so the ledger does not depend on that level; the
application's own handlers are passed only the records they would have had. An exception
raised inside one of Earful's scripted providers or its output does invalidate it. The
framework would treat it as a provider that failed and carry on, so it is recorded in
`harness_errors`, as `the scripted voice raised KeyError: ...`.

The harness refuses to return an invalid run unless asked to: `run_case` raises
`InvalidRun`, which carries the result so the ledger can still be inspected.

## Hashing

A ledger is normalized before hashing: keys are sorted, separators are fixed, and random
framework identifiers (`item_3f2a…`) are replaced by first-appearance ordinals
(`item_#1`). The hash is SHA-256 over the normalized lines, each followed by a newline,
so `shasum -a 256` of a normalized ledger file equals its hash.

An identifier is replaced only where the framework's own identifiers are recorded: a field
named `id` or `speech_id`, in a `fw.*` or `application` event or in a context item of
`llm.request`, `memory.committed` or `history.final`. There, a letter-led prefix that ends
in `_` followed by 12 lowercase hexadecimal digits becomes that prefix, `#` and a number:
1 for the first identifier with that prefix in the ledger, 2 for the next. The same
identifier gets the same ordinal everywhere, so references between events survive.

Nothing else is rewritten. A payload, a tool's arguments and output, a call id, a
transcript and a reply are hashed as recorded, including a value that looks like a
framework identifier. Two runs that differ in an order number have different hashes. A
run seeds Python's `random` module and virtualizes `datetime.datetime.now()`,
`datetime.datetime.utcnow()`, `uuid.uuid4()`, and `secrets` (`choice`, `token_bytes`,
`token_hex`) from the case's seed, so identifiers and timestamps the application draws
from them repeat deterministically across runs.

## Reference ledgers

`tests/golden/` holds one normalized ledger per case and supported release. Every
platform must reproduce them byte for byte: the test suite compares a fresh run with the
committed file, and `scripts/repeat.py --check` does the same over 120 runs.

Checking never writes. `scripts/check_all.sh --update` is the one way the reference
ledgers change; the diff it produces is reviewed like any other change.

## Comparing releases

`compare_view` in `src/earful/core/ledger.py` drops what differs between releases for
reasons unrelated to behaviour: the release itself (`framework` in `run.start`) and the
run id derived from it. Everything else is kept. On `barge_in_mid_word`, the comparison views of 1.6.6 and 1.8.12
differ only in when the session closes.

## Versioning

`earful.ledger/2` is the ledger format (`schema_minor` 0). An optional field can be added
to it without a new major version: readers ignore fields they do not know, and a field
that is absent means what it meant before the field existed. Such an addition raises
`schema_minor` once a release has shipped without it. A new kind, a new required field, a
change to the type or meaning of an existing field, or a change to a rule that spans
events is a new major version, with its own schema file. A change that alters what a
recorded ledger hashes to regenerates the reference ledgers.

`earful.ledger/2` replaces `earful.ledger/1` (last read by Earful 0.3.3). It adds explicit
lineage (`call`, `part`, `handle` on `tts.synthesized`; `handle`, `step`, `agent` on
`llm.request`; `parts` and `speeches` on context messages; `witnesses` on `run.start`),
adds `memory.committed`, `app.raised`, `provider.fault_injected`, `realtime.truncated`,
and `stalled`/`stalled_reason` on `run.end`, and removes `attribution`/`candidates` on
`tts.synthesized`.
