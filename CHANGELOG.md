# Changelog

What changes for someone who uses Earful, release by release. The format is
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the version numbers follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The ledger, case and bundle
formats have versions of their own
([`docs/ledger.md`](https://github.com/smartfox96/earful/blob/main/docs/ledger.md), Versioning).

## [Unreleased]

## [1.0.3] - 2026-12-12

- Support pipecat-ai 1.18.0. `earful[pipecat]` accepts releases from 1.16 up to, and not
  including, 1.19.
- Test livekit-agents 1.9.2, the release `pip install "earful[livekit]"` installs, so a
  first run prints no `UntestedRelease` warning.
- The README quickstart runs from a PyPI install: it downloads the two files of the
  booking example in place of asking for a checkout.
- `docs/quickstart.md` shows a production worker, `examples/worker`, tested through its
  own entrypoint: an agent whose constructor needs arguments, an HTTP request at
  startup, and a tool that writes through a client of its own.
- A LiveKit entrypoint can build a plugin turn detector, such as `MultilingualModel()` or
  `EnglishModel()`. `JobContext.inference_executor` is there to hold, the detector is
  built without its downloaded files, and the scripted turn detector replaces it. A model
  the application runs through the executor makes the run invalid.
- `expressive` on `AgentSession`, on `Agent` and in `update_options` is passed to
  livekit-agents as written. The scripted voice declares no markup, so livekit-agents
  leaves expressive speech off and the run is the one without the option.
- An exception raised during a LiveKit run no longer carries a `ModuleNotFoundError` for
  `livekit.plugins` in its traceback when the Silero plugin is not installed.

## [1.0.2] - 2026-12-11

- A1 now reports an ambiguous write when an aiohttp request ties an intent retirement
  on Python 3.10 or 3.11. Saved ledgers give the same verdict on any Python version.
  HTTP cases with intent retirements now record aiohttp's write behavior in the header,
  which changes their ledger hashes. Older ledgers treat tied aiohttp writes as ambiguous.
- Build source distributions from the release files at the repository root so a nested
  checkout cannot contribute older copies of the package or its fixtures.
- Support official Pipecat `async def bot(runner_args: RunnerArguments)` entrypoints with
  virtualized `create_transport(runner_args, transport_params)` (preserving configured VAD
  and turn analyzers), `VirtualTransport` lifecycle events (`on_client_ready`,
  `on_participant_joined`), `WorkerRunner` signal/`auto_end=False` lifecycle handling,
  quiet `earful init` with direct-function schemas, `Case.check()`, and full `RunResult`
  diagnostics parity.
- Support LiveKit in-process `Toolset`s (including `EndCallTool`), `ToolFlag.CANCELLABLE`
  built-in task tools on 1.9.x, `BackgroundAudioPlayer` virtualization, `AgentServer` /
  `WorkerOptions` entrypoints with automatic `prewarm` extraction and `silero.VAD.load`
  stubbing, SIP participant / room metadata and disconnect fidelity, `Agent.update_options`,
  exact `ToolResult` / `BaseException` return semantics, and stacked `@effect_tool` /
  `@witnessed` decorators; refuse `MCPToolset` and unsupported session/agent options by
  name.
- Harden core checking, search and reporting: pre-split TTS markup/markdown/emoji
  projection across M1/A3/`expect.word_played`, `semantic_vad` / `turn.late_eou` M2 timing,
  same-instant STT/tool-return and sliding-window `ContextPolicy` edge cases, strict
  `METAMORPHIC/noise-invariance` and `retry-idempotency` reduction invariants, fresh-process
  confirmation of shrunk failures, `Effect` body-replacement vs target/run_body badges in
  ledgers and HTML reports, and bounded HTML payload rendering.
- Isolate host system proxies (`urllib.request.getproxies` and all `*_PROXY` env vars) and
  `AF_UNIX` connects during virtual runs, rebind direct `from time import ...` references
  without breaking `freezegun`/`time_machine` in mixed pytest suites, normalize virtual
  HTTP URLs and redact secret query parameters, make `earful init` package-aware for `src/`
  layouts, and harden `earful record` for multi-provider OpenAI-compatible endpoints
  (`User-Agent`, Azure query URLs, `--api-key`, local endpoints, SSE edge cases, and
  barge-in context sanitization).
- Export `Bundle`, `Comparison`, `CrossCheck`, `Plan`, and `Earful` in the typed public
  surface (`py.typed`), widen `Case.speeches` / `Case.allow_app_errors` to covariant
  `Sequence`, preserve decorator signatures on `@witnessed` / `@effect_tool`, and isolate
  sibling `examples/*` directories when run from the repository root.
- Scrub host `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY` environment variables
  inside virtual runs, refuse explicit proxy and WebSocket upgrade requests by name with
  fix hints, widen idempotent HTTP retry attribution, and render `retry_of` in text, JSON
  and HTML reports.
- Unwrap LiveKit `ToolResult` outputs while preserving `reply_required`, refuse
  `RunContext.update()` and non-default `on_duplicate` tool policies by name, distinguish
  missing Pipecat tool handlers at dispatch time, and narrow M2 same-instant turn ties to
  genuinely new user turns.
- Align LiveKit's `TranscriptSynchronizer` to Earful's `seconds_per_letter` rate so
  `ahead_us=0` holds without drift, project TTS markup/markdown/emoji surface forms onto
  spoken words in M1 and M2, and merge parallel/background/HTTP tool waits by interval
  union in L1.
- Commit OpenAI Realtime conversation and function-call items on emit rather than at
  response preparation, mirror server items in LiveKit `RealtimeSession.chat_ctx`, match
  recorded OpenAI GA Realtime wire event ordering, and model `turnprobe`-calibrated
  `semantic_vad` wait times across eagerness levels.
- Read plain-English failure labels beside rule IDs in the checker, search, replay,
  pytest output, and HTML reports.
- Find the source of blocked HTTP, socket, DNS, thread, and file-descriptor work in
  the run diagnostic. Each message shows how to model the work in the test.
- Open all four historical failure timelines and the booking timeline from the
  README. The Earful skill scaffolds a test from an existing entrypoint, and the
  full booking walkthrough is in `docs/quickstart.md`.
- Pipecat observes public tool registrations and advertised tool schemas in cascade
  and realtime entrypoints. Scripted bots use word timestamps by default. Entrypoints
  follow their voice's setting unless the case explicitly overrides it.
- Use `Effect(target=...)` to run a real tool with an async service stand-in. Use
  `Effect(run_body=True)` to make a backend write before the real tool runs.
- Standard searches try 2 ms and 10 ms offsets at control transitions. Pair searches
  combine two boundary moves. Use `--thorough` or `preset="thorough"` to enable pairs
  and sample all five offsets at word ends.
- The Pipecat corpus has 28 reference ledgers and 18 more application shapes. The
  LiveKit and Pipecat Q&A examples test retrieval, interruption and a follow-up write.
- Confirm search failures and bundle replays in fresh processes. Fix clock and entropy
  determinism, turn placement, and several verdict and adapter edge cases.
- Serve virtual HTTP at the transport layer, including streamed or multipart bodies,
  connection faults and client-owned timeouts. Report internal Earful errors with
  dedicated exit status `4` (while uncaught application errors are recorded as
  `app.raised` / exit `3` or setup refusals exit `2`).
- Note: recorded ledger hashes changed since `1.0.0` due to `TranscriptSynchronizer` rate
  alignment, `Effect` metadata (`replaces_body` / `target`), realtime commit timing, and
  adapter parity updates.

## [1.0.1] - 2026-12-11

The release stopped in CI before publication. See the 1.0.2 release notes for its changes.

## [1.0.0] - 2026-12-04

- Write sequential user turns with `Turn` or `UserSpeech.after_reply`. Set `barge_in`
  to interrupt a reply during playout. Recording measures each live reply on the virtual
  clock and reuses it when calibrating later turns.
- Generate tests from LiveKit and Pipecat entrypoint functions, including Python files
  with hyphenated names. LiveKit agent classes with their own providers get a session wrapper.
- The pytest fixture supports `record`, `metamorphic`, `diff`, `cross_check` and search
  presets. Failing tests save expectation and metamorphic evidence under `.earful/` and
  save both ledgers and reports for a divergent diff.
- `earful.bundle/1` minor version 3 freezes and replays failures of `expect/<name>`
  and `METAMORPHIC/<relation>`. HTML timelines render `http.requested`,
  `provider.fault_injected`, `realtime.truncated`, `memory.committed`, `app.raised`,
  `app.config_changed` and `user.transcript_interim`. They also show stalled `run.end`
  events and expectation verdicts.
- Use `--quick`, `preset="quick"` or `--earful-preset=quick` for a smaller search schedule.
  Differential search uses timing boundaries from both implementations and supports
  seeded random sampling and parallel workers.
- The virtual clock guards synchronous network sockets, runs `asyncio.to_thread` inline
  and supplies the UTC date to `date.today()`. Virtual datetimes support Pydantic schemas.
  Scripted aiohttp routes accept async-iterable bodies. Cases can allow daemon threads
  and named application errors.
- LiveKit entrypoints support `prewarm=`, the process executor type, `is_fake_job()`,
  track publishing and the RPC registration decorator. An agent-level realtime model
  selects the realtime harness. Pipecat 1.17 `LLMTurnCompletionUserTurnStopStrategy`
  runs on scripted endpointing. Pipelines with a secondary LLM or TTS are refused.

## [0.9.1] - 2026-12-03

- On Python 3.10 and 3.11, an exception that Earful's scripted providers or sink raise
  in an event-loop callback is reported once, as a harness error.

## [0.9.0] - 2026-12-03

### HTTP tools, search and recorded policies

- Run unmodified `httpx.AsyncClient` and `aiohttp.ClientSession` calls against
  declared routes with scripted writes, idempotency keys and connection resets.
- Sample seeded multi-fault and timing combinations with `earful search --random`
  and reduce eligible failures to a replayable example.
- Record Chat Completions replies with `earful record` and replay them offline with
  `RecordedModel`, claim annotations and a policy fallback.
- Read declared `aiohttp` response bodies incrementally. Report missing cassettes
  even when a fallback policy is configured, and show provider error details when
  recording fails over HTTP.
- Check intent and route tool names after an entrypoint has run so tools from
  earlier handoff stages can be used. Keep reduced random search failures outside
  the trial count.
- Keep a bundle for the lost realtime tool result from livekit/agents#6569 and judge
  the same interrupted booking on LiveKit and Pipecat.
- Reran the [voice application and incident measurements](docs/measurements/voice-applications.md)
  on frozen application revisions, including offline recording and replay comparisons.

### Adapter compatibility

- Reproduced pipecat-ai/pipecat#5823 and kept a replayable bundle for the silent
  reply after a reservation commits.
- Added five shared LiveKit and Pipecat reference conversations with matching
  verdicts, committed effects, and liveness.
- Generated the [compatibility matrix](docs/compatibility.md) from release data
  and capability tests.
- Kept Pipecat framework logs quiet during programmatic `run`, `keep`, `replay`,
  and `cross_check` calls.

### Entrypoints and realtime

- **Unmodified application entrypoints (`Case(entrypoint=...)`).** Both adapters now run
  production entrypoints directly inside an in-memory container without refactoring into
  an agent or bot factory:
  - LiveKit: `Case(entrypoint=my_entrypoint, ...)` runs `entrypoint(ctx)` inside an
    in-memory `JobContext` and `Room` (`room_name`, `job_metadata`, `participant_identity`,
    `participant_attributes`), substituting STT, LLM, TTS, VAD and turn detectors in place
    and recording substituted roles in `run.start`'s `scenario.substituted`.
  - Pipecat: `Case(entrypoint=run_bot, ...)` runs `run_bot(transport, runner_args)` (or
    1-arg `run_bot(transport)`) inside an in-memory `VirtualTransport` and
    `FakeRunnerArguments` (`runner_args_body`, `session_id`), firing connect/RTVI handlers
    and virtualizing STT, LLM, TTS, `VADProcessor` and `TurnAnalyzerUserTurnStopStrategy`
    in place.
- **Realtime speech-to-speech support.** Unmodified entrypoints using LiveKit
  `RealtimeModel` or Pipecat `OpenAIRealtimeLLMService` run against Earful's in-process
  realtime server (`ScriptedRealtimeServer`), emitting stamped audio, server-VAD events,
  `user.transcript_interim` events, and `realtime.truncated` events checked for truncation
  accuracy under M1.

### Contracts and oracles

- **Contracts `earful.contracts/3` and reports `earful.report/3`.**
  - Explicit lineage (`call`, `part`, `handle` on `tts.synthesized`; `parts` and `speeches`
    on context items) replaces word-matching candidate readings, removing
    `audio-unattributed`, `readings-over-cap`, and `Report.reading` / `Report.readings`.
  - `ContextPolicy`, `mark_context` and `context_op` declare intentional context edits
    (sliding windows, PII redaction, synthetic turns/tools, compacted tool outputs, fresh
    handoffs); unmarked uncorrelated transforms report `undeclared-context-transform`.
  - M1 checks `memory.committed` commit points and `realtime.truncated` (`audio_end_ms`
    vs sink playout) alongside model contexts and final history, and adds `M1/rule 1`.
  - L1 checks the single end-to-end turn obligation (`L1/milestone 3`) and adds
    `L1/stalled` when a non-livelocked run fails to settle within `drain_timeout` (recording
    intermediate steps as diagnostic notes).
  - Uncaught exceptions outside witnessed tools are recorded as `app.raised` and reported
    on `Report.app_errors` on both LiveKit and Pipecat.
  - Runtime session option changes (`session.update_options` on LiveKit) emit
    `app.config_changed`, resolved by time across L1, L2, and M2 (unsupported mid-run
    `turn_detection` overrides are refused).
  - Out-of-band model calls (`session.llm.chat` on a scratch context in LiveKit;
    `run_inference` or a non-pipeline `LLMContextFrame` in Pipecat) are recorded with
    `side: true` on `llm.request` and excluded from conversation turn integrity checks.
  - Cross-agent `M1` and `M2 rule d` scoping, speech-handle request ordering for tool
    `generate_reply` calls (`requested_seq`), turn withdrawal in `L1`, uninterruptible
    speech handling in `L2`, address normalization in `tool.raised`, and starting-history
    stripping that preserves live conversation items.
- **Temporal expectations (`earful.expect`).** Composable trace algebra over ledger events
  (`event`, `user_speech`, `model_call`, `tool_call`, `effect_committed`, `word_played`,
  `sink_audible`, `agent_state`; `always`, `never`, `eventually`, `within`, `before`,
  `previously`, `henceforth`, `holds_until`; `&`, `|`, `~`, `>>`), evaluated by
  `check(events, expect=[...])` and searched/minimized as `expect/<name>` by
  `explore(..., expect=[...])`.
- **Zero-config metamorphic checks (`metamorphic`, `--metamorphic`).** Built-in
  `noise-invariance` and `retry-idempotency` sweeps that shrink violations to a minimal
  reproducing case (`METAMORPHIC/<relation>`).
- **Differential search (`diff`, `compare_ledgers`, `diff_runs`, `diff_environments`,
  `earful diff`).** Compares two scenarios, two ledgers, or one scenario across two Python
  environments (`--env-a` / `--env-b`) on `effects`, `spoken`, `liveness`, `verdicts`, and
  `memory` (with `fault_profile` / `--fault-profile`), shrinking the first divergence.

### Search, provider fidelity and lifecycle faults

- **Provider and lifecycle faults (`--fault-profile`).** Eleven provider faults
  (`stt.trailing_interim`, `stt.revise`, `llm.stall`, `llm.cancelled_stream`,
  `llm.tool_only`, `tts.drop_word_events`, `tts.burst`, `tts.stall`, `tts.reconnect_delay`,
  `turn.early_eou`, `turn.late_eou`) and three lifecycle faults (`user.mid_speech_hangup`,
  `client.duplicate_write`, `session.close_with_write_pending`), selectable individually via
  `Fault` / `faults=` or by profile (`fault_profile="backend"`, `"providers"`,
  `"lifecycle"`, or `"all"`). Every fault records `provider.fault_injected` in the ledger and
  is placed from a single declarative table across LiveKit and Pipecat, cascade and
  realtime.
- **Provider fidelity and adapter parity.**
  - Unified tool-offer validation (`tool_choice`, `parallel_tool_calls`, advertised schemas)
    and deterministic token usage (`llm.response.usage`, framework usage
    metrics and realtime `response.done.usage`) across LiveKit and Pipecat, cascade and
    realtime.
  - Sub-threshold VAD burst filtering, 50 ms frame-step VAD inference ticks, and L2
    interruption-point clamping at `vad_start`.
  - Progressive cumulative mid-speech STT interims delivered in strict chronological order.
  - Paced 20 ms voice chunk streaming (`Case.tts_synthesis_rate`, default `2.0`,
    round-tripped in `earful.case/1` when non-default and recording optional
    `providers.tts.chunk_interval_us`), plus LiveKit `session.say(..., audio=...)`
    supplied-audio tracking (`tts.synthesized.supplied_audio`) without relaxing `StampReader`.
  - Pipecat `result_callback(None)` silence parity, cancelled tool-call error attribution,
    final-chunk clear completion handling, and LiveKit `session.aclose` refusal inside a
    running tool.
  - Canonical real-provider trace equivalence tests covering Silero VAD, streaming STT,
    streaming Chat Completions LLM, streaming TTS, and OpenAI GA Realtime WebSocket wire
    events.

### Runs

- Deterministic virtual wall clock and entropy: virtual runs now virtualize
  `datetime.datetime.now()`, `datetime.datetime.utcnow()`, `uuid.uuid4()`, and `secrets`
  (`choice`, `token_bytes`, `token_hex`) from the virtual clock and case seed.
- A run without a hangup ends the same way on LiveKit and Pipecat. Within `drain_timeout`
  it waits until the agent is quiet, every backend write under way has its outcome and
  every L1 deadline has passed. It then asks the framework to end and reads the final
  history once it has. A LiveKit write still in flight is no longer cancelled.
- A framework that ends the conversation on its own, such as a tool that shuts the
  session down, ends the run. `run.end` records when and the reason it gave, and L1 and
  M2 owe nothing after it.
- A non-livelocked run that fails to settle within `drain_timeout` records `stalled` and
  `stalled_reason` on `run.end` and fails `L1/stalled`; a livelocked task that never lets
  the event loop wait still invalidates the run within seconds.
- On LiveKit the scripted user's microphone sends a frame every 50 ms for the whole call,
  as LiveKit's room input does, voiced while the user speaks. Every VAD and recognizer
  stream counts from one origin. An agent or task that takes over the call hears the
  user: an `AgentTask` awaited in `on_enter` no longer misses what the user says to it.
  A recognizer stream transcribes a speech only if the voice of its end reached the
  stream. Speech the framework keeps from its recognizer, as while a reply that cannot
  be interrupted plays, has no transcript, and so has speech while the application has
  audio input off. On Pipecat, speech that ends while the STT service is muted has no
  transcript.
- A task that polls with `asyncio.sleep(0)` moves the virtual clock as real time would,
  and an infinite timeout works as on a real loop. A second run started on another
  thread of the same process is refused in one line.
- The check of a run's ledger looks at each context item once, however many model
  requests repeat it, so a run whose model calls tools for its whole length is checked
  in seconds.

### Results

- `run.end` lists the application's tasks and timers still running at the end, and each
  declared effect, delay or fault the run never reached. The result prints both. A2 cannot
  pass while the application has left work running (`A2/work-pending`).
- A replay names a kept delay or fault that never applied, and is not clean.
- A search window names the fault it was measured under. An end passes only where a run
  beyond it was judged, and the reach stops at 30 s.

### Formats

- **Ledger `earful.ledger/2`** replaces `earful.ledger/1` (last read by Earful 0.3.3).
  Adds explicit lineage (`call`, `part`, `handle` on `tts.synthesized`; `handle`, `step`,
  `agent` on `llm.request`; `parts` and `speeches` on context messages; `witnesses` on
  `run.start`), adds `memory.committed`, `app.raised`, `provider.fault_injected`,
  `realtime.truncated`, and `closed`/`pending`/`unapplied`/`stalled`/`stalled_reason` on
  `run.end`, updates `user.origin.by` to `microphone`/`pipeline`, and removes
  `attribution`/`candidates` from `tts.synthesized`.

### Frameworks

- livekit-agents 1.9 is supported, with pinned tests for 1.9.0 and 1.9.1. `earful[livekit]` accepts
  releases up to, and not including, 1.10.

## [0.3.3] - 2026-11-26

- Existing LiveKit cases run with silence-based turn detection. Run and
  search results describe the session Earful built. Recognizable speech-to-speech
  setups are refused with the model's name.

- A first test generated by `earful init` exercises a conversation. Use `--write TOOL`
  to test a known durable write and its retry. Setup reports the functions it could see
  and refuses incompatible providers, coroutine bot factories and unusable constructors.
- L1 accepts `tool_wait_us` allowances by tool name. A handoff can start a fresh context.
  The checker follows later user turns and identifies uncertain earlier memory with
  `handoff-context`. Results name tools that raised and identify untested framework releases.
- Pipecat 1.16.0 and 1.17.0 are supported. Results identify the pipeline the case ran.
  Conflicting or late function registrations, catch-all effects, and manual summaries
  using a dedicated model are refused.

The [application and incident measurements](docs/measurements/voice-applications.md) record the
results for the twenty applications and ten eligible incident reports.

## [0.3.1] - 2026-11-24

LiveKit and Pipecat share the case fields and run lifecycle. Both reproduce the
reference ledgers from 0.3.0.

## [0.3.0] - 2026-11-23

### Runs

- A case is checked before it runs, on both adapters, and one that cannot run is refused
  in one line: a time that is negative, not a number or beyond the clock's range, a
  transcript that is not text, `expects_reply` on a speech with no words, an `nth` that
  is not a whole number, an intent whose `tools` is not a list of names, and
  `reissue_allowed` naming an intent the case does not declare. An intent that names a
  tool the agent does not have is refused too.
- A scripted reply whose `ttft` is longer than its `duration` makes the run invalid.
- A run whose tool calls `sys.exit` is refused in one line that names the tool.
- On LiveKit, `userdata` in `session_kwargs` is copied for each run, so every run of a
  case starts from the same data. A value that cannot be copied is refused.
- On Pipecat, a bot that returns no `LLMContext` is refused, and a processor that reports
  an error makes the run invalid once, under the processor's name.
- A backend write whose payload is not a JSON object, or whose key is not a string, is
  refused and takes no request number.
- A ledger file is read as UTF-8, with or without a byte order mark.
- `run_virtual` works with `pip install earful` alone: it reads pydantic models only
  where the application has imported pydantic.

### Contracts

- A verdict that fails keeps the code of each piece of evidence it also lost.
- A ledger is not valid when a number that must be an integer is a float, when it holds
  no final history or more than one, when a tool call carries a call id no model response
  asked for, when a receipt is committed twice, or when a playout repeats a word stamp.

### Search

- A search's first line counts the rules that fail it, without the ones `allow` names.
- A scenario that calls `sys.exit`, or meets an error of the operating system, is a case
  the search reports as refused.
- A reduced case keeps each speech the author wrote that the failure did not change, also
  where several speeches have the same words, and holds no difference from the author's
  case that the failure can do without.

### Bundles and replay

- A kept loss of evidence replays. `earful replay` prints `loses the evidence`, and counts
  a run that shows the loss when another repeat gives a verdict. Evidence lost for other
  contracts is listed apart from the other rules broken (`other_evidence_lost` in JSON).
- A run from a saved case leaves the scenario's own case as it was.

### Command line and pytest

- `earful run` and `earful check` exit 1 when a rule is broken, and 3 when evidence was
  lost and no rule broke, unless `--allow` names each lost code.
- Refused in one line with exit status 2: a ledger whose `schema` is not text, a ledger
  that is not valid given to `earful report`, a directory given where a file is read or
  written, `search --out` without `--keep` or naming a file, `--stretch-ms` without
  `--pairs`, and `crosscheck` of a bundle with `--case`.
- The command prints none of Pipecat's debug log.
- The pytest fixture keeps the evidence of each test in a directory of its own, also for
  tests whose ids differ only in characters a directory name leaves out. Its failure text
  names the evidence a run lost.

### Documentation

- [`docs/limits.md`](https://github.com/smartfox96/earful/blob/main/docs/limits.md#known-defects-of-earful)
  lists the situations in which Earful reports a wrong result, and a test holds the list
  to the expected failures in the repository.
- The stand-in service of the testing page declares its intent, and
  `examples/pipecat_booking` offers its model the booking tool.
- Every page states the one pipecat-ai series that is supported, 1.16.

## [0.2.0] - 2026-11-22

### Frameworks

- A Pipecat adapter, `earful.pipecat`, for pipecat-ai 1.16 on Python 3.11 or later:
  `pip install "earful[pipecat]"`. A case can run its own pipeline around Earful's
  scripted ends (`Case.pipeline`). [`docs/pipecat.md`](https://github.com/smartfox96/earful/blob/main/docs/pipecat.md) covers a
  first scenario, a bot that speaks first, and what cannot run.
- `earful.scripted` holds what both adapters share: the virtual clock, the scripted user,
  model and voice, and a case's intents, delays and faults.
- An adapter refuses to import on a framework release outside the range its extra
  accepts, and warns once (`UntestedRelease`) on an untested release inside it.
  livekit-agents 1.8.13 is tested.
- A LiveKit run takes only the session and agent options Earful models, and refuses any
  other in one line before it starts
  ([`docs/compatibility.md`](https://github.com/smartfox96/earful/blob/main/docs/compatibility.md#the-options-earful-models-on-livekit)).
  `Case.allow_interruptions` and `Case.preemptive_generation` set those two session
  options. An agent that becomes active during the run is held to the same table.
- A LiveKit run ends once the agent is quiet, with no tool running and no reply generated
  or played, waiting up to `drain_timeout`.
- On LiveKit a scripted reply keeps to what the request allows. A tool call under
  `tool_choice="none"`, none under `"required"`, another tool than the one named, or two
  calls under `parallel_tool_calls=False` makes the run invalid.
- On Pipecat a function the bot registers after `bot()` returns makes the run invalid.
  A pipecat-ai release that keeps the private names the scripted model reads elsewhere
  is refused before the run.
- Reference scenarios with committed ledgers in `earful.livekit.cases` and
  `earful.pipecat.cases`, and `examples/pipecat_booking`, the booking example as a
  Pipecat bot.

### Runs

- A run is invalid if it starts a thread or a child process, waits on a file descriptor,
  is woken from another thread, or a scripted provider raises. `time.monotonic`,
  `time.monotonic_ns` and `time.perf_counter_ns` read the virtual clock
  ([`docs/compatibility.md`](https://github.com/smartfox96/earful/blob/main/docs/compatibility.md#the-virtual-clock) lists every
  read).
- A scripted model call to a tool the agent does not offer, or with an argument the tool
  does not take, makes the run invalid.
- A run is invalid if a segment reaches the output at another sample rate than the
  voice's, or a word arrives with part of its audio missing or with more audio than it
  has.
- The ledger header records the history an agent starts with (`history`), which the
  contracts leave out of every context, when the framework ends a turn
  (`turn_end_delay_us`), and a tool call that hands over to another agent (`handoff`).
  `earful.ledger/1` is at `schema_minor` 1.
- A ledger's hash does not depend on the logging level or on an OpenTelemetry tracer
  provider. `framework_warnings` counts every warning livekit-agents logs.
- `run`, `explore` and `cross_check` take a case as data in `data=`, run with the seed it
  holds. A different `seed` with it is refused.

### Contracts

- The contracts are `earful.contracts/2`
  ([`docs/contracts.md`](https://github.com/smartfox96/earful/blob/main/docs/contracts.md)).
- A verdict that was not judged carries a code: nothing to judge gives `not_exercised`,
  evidence lost gives `unobservable`. Evidence lost fails `assert_contracts` and a search
  unless `allow` names its `CONTRACT/CODE`, and a search reports it as a rule with the
  change that caused it. `assert_contracts(require=[...])` fails when a named contract
  got no pass or fail. The report format is `earful.report/2`.
- M1 rule 2 fails a reply that played to its end and is absent from memory, whatever
  `behind_us` is.
- M2 rule f: a tool call or result shown to the model has the name and the arguments of
  the call the model made. Rule e holds tool items and replies to their place among the
  user turns. Rule d loses its evidence for a tool that ran without the call id the model
  asked for.
- M2 and L1 judge a conversation that is handed over to another agent.
- L2 holds a reply that starts at the interruption point to the stop bound, and has
  nothing to judge for a speech with no reply under way or waiting to play.
- A1, A2 and A3 are unobservable for a tool call that leaves nothing in the backend.

### Search

- A search prints how many cases it is about to run, and `--max-runs` (`max_runs=`)
  stops it there. A search stopped by its budget is incomplete and fails.
- Its report gives each contract's counts of pass, fail, nothing to judge and evidence
  lost, and how many runs it made and what for.
- A search fails when it judged none of its cases, tried none, a case raised, or a run it
  made to find where to put things could not be judged. It says why each case was not
  judged.
- With `pairs`, a search puts a second fault on a write that exists only because the
  first one failed.
- The shrinker repeats its passes until a round removes nothing.

### Bundles and replay

- A bundle is written only for a failure that repeats. Its manifest records a digest of
  each file, which `earful replay` checks before it runs. Loading refuses a manifest whose
  rule no contract has, or whose recorded ledger does not break it.
- A replay is reproduced when every run breaks the rule, and clean when the contract
  passed in every run. Otherwise it is not judged, and `earful replay` exits 3. It prints
  the contract's outcome with its code, and any other rule that broke.
- A kept bundle's directory starts with its framework, `lk-` or `pc-`.

### Command line and pytest

- The `earful` command and the pytest fixture choose the adapter from the scenario or the
  bundle they are given.
- `earful init` writes a first test for a livekit-agents agent class or a Pipecat bot
  function, from its tools. The test's model calls a failed tool once more, and its search
  fails on a write repeated with no idempotency key.
- A mistake in a scenario, or a scenario whose own code raises during a run, is refused in
  one line with exit status 2. `allow=` and `--keep` refuse a rule that does not exist.
- The fixture's `explore` takes the adapter's keywords by name, and its `keep` takes
  `repeats`. A test's `.earful/<test>/` directory is cleared when the test starts.
- `help()` shows `run`, `explore`, `cross_check`, `keep` and `replay` as functions of their
  adapter.

### Documentation

- Pages for the API ([`docs/api.md`](https://github.com/smartfox96/earful/blob/main/docs/api.md)), the messages Earful prints
  ([`docs/troubleshooting.md`](https://github.com/smartfox96/earful/blob/main/docs/troubleshooting.md)), every limit
  ([`docs/limits.md`](https://github.com/smartfox96/earful/blob/main/docs/limits.md)), the terms
  ([`docs/glossary.md`](https://github.com/smartfox96/earful/blob/main/docs/glossary.md)), scripting the model
  ([`docs/scripting.md`](https://github.com/smartfox96/earful/blob/main/docs/scripting.md)) and writing an adapter
  ([`docs/adapters.md`](https://github.com/smartfox96/earful/blob/main/docs/adapters.md)).

## [0.1.1] - 2026-11-18

### Added

- `earful init module:Class` writes a first test for an agent from the agent's own
  function tools. The test runs as written.
- `EARFUL_WORKERS` sets how many worker processes a search starts when no number is
  given. The pytest fixture and `earful search` read it.
- [`skills/earful/SKILL.md`](https://github.com/smartfox96/earful/blob/main/skills/earful/SKILL.md),
  one page that tells a coding assistant how to write and read an Earful test.
- `docs/testing.md` shows how to keep a failing test's reports as an artifact in CI.

### Changed

- Under pytest, `--earful-workers` defaults to `auto`: a search of a scenario that can
  be imported starts one worker process per processor. A number on the command line or
  in the call is used as given.
- The README opens with the report of a failing run and links to two example reports.

## [0.1.0] - 2026-11-18

The first release.

### Added

- A livekit-agents `AgentSession` run on a virtual clock against a scripted user, a
  scripted model, a scripted voice and a fake backend, and recorded as a ledger that is
  the same byte for byte on every run. Tested with livekit-agents 1.5.6, 1.5.7, 1.6.5,
  1.6.6 and 1.8.12, on Linux and macOS, Python 3.10 to 3.14.
- Seven contracts decided from the ledger alone: A1, A2, A3, M1, M2, L1 and L2
  ([`docs/contracts.md`](https://github.com/smartfox96/earful/blob/main/docs/contracts.md)).
- A search of the timings and backend faults near a scenario, the reduction of a
  failing run to a small case, and a bundle that replays it.
- A report of a run as one HTML page: a timeline, the verdict of each contract and
  every event.
- The `earful` command (`check`, `run`, `search`, `replay`, `crosscheck`, `report`) and
  the `earful` pytest fixture.
- The formats `earful.ledger/1`, `earful.case/1` and `earful.bundle/1`, each with a
  JSON Schema.

[Unreleased]: https://github.com/smartfox96/earful/compare/v1.0.3...HEAD
[1.0.3]: https://github.com/smartfox96/earful/compare/v1.0.2...v1.0.3
[1.0.2]: https://github.com/smartfox96/earful/compare/v1.0.0...v1.0.2
[1.0.1]: https://github.com/smartfox96/earful/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/smartfox96/earful/compare/v0.9.1...v1.0.0
[0.9.1]: https://github.com/smartfox96/earful/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/smartfox96/earful/compare/v0.3.3...v0.9.0
[0.3.3]: https://github.com/smartfox96/earful/compare/v0.3.1...v0.3.3
[0.3.1]: https://github.com/smartfox96/earful/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/smartfox96/earful/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/smartfox96/earful/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/smartfox96/earful/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/smartfox96/earful/releases/tag/v0.1.0
