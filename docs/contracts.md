# Contracts

This document defines what Earful checks, as contracts version `earful.contracts/3`. The
checker (`src/earful/core/checker/`), the ledger schema and the deliberate breaks that
prove the checker works are all built against it. Section 10 records what the
checker measured on the reference ledgers. The default policy values rest on those
measurements.

```python
from earful.core.checker import check
report = check(events)          # events: the lines of one ledger
report.outcomes()               # {"A1": "not_exercised", "A2": "fail", ...}
report.failures                 # every failed verdict, with the events it rests on
```

`earful check LEDGER.jsonl` prints the same from a file. The checker reads only
the ledger: it imports neither the scenario nor the framework under test.

## 1. What a contract is

A contract is a statement about one run that can be decided from the run's ledger alone.
The test author declares which contracts apply and with which policy. A violation means
the run contradicted the declared contract. Whether the framework has a defect is a
separate question, covered in section 7.

Earful does not judge answer quality, speech recognition accuracy, voice quality or
whether a conversation achieved its goal.

## 2. Evidence

### 2.1 Witnesses

Every ledger event names the witness that observed it.

| Witness | What it knows | How it knows |
| --- | --- | --- |
| `world` | What the scripted user said and when; what text was synthesized; when each tool was called and what it returned; which provider faults fired | Earful's own scripted providers and tool witness did these things |
| `sink` | Which audio samples were consumed and when; every pause, resume and clear it was told to perform | It is the audio output, and reads word stamps out of the samples |
| `backend` | Every write requested, committed, deduplicated or failed | It is the store the tools write to |
| `llm` | The exact context shown to the model on each call, what the model answered, assistant messages committed to memory, and realtime truncations | It is the scripted model and memory witness |
| `application` | Exceptions that escaped application code outside a witnessed tool (`app.raised`) | Earful's runtime hooks; reported on `report.app_errors` |
| `framework` | The framework's public events: state changes, items added, speech handles | The framework reported them |
| `harness` | Run boundaries and the final chat history read back from the session | Earful's runner |

### 2.2 Which evidence may decide a verdict

Each contract compares a **judged record** with a **reference record**.

- The reference record is always something Earful did or measured itself: `world`, `sink`
  or `backend`, or what the scripted model answered (`llm.response`).
- The judged record is the system's behaviour as seen from outside it: the context
  presented to the model (`llm.request`), committed assistant memory (`memory.committed`),
  realtime truncation offsets (`realtime.truncated`), the audio that reached the output
  (`sink`), or the writes that reached the store (`backend`).
- `framework` events never decide a verdict. They are attached to a verdict as
  explanation, and they may supply correlation identifiers.
- The final chat history (`harness`) is framework state read back by Earful. M2 judges
  it as a context of its own: it is what the next model call would have been shown, and
  the last turn of a run is in no other context. M1 judges a text against committed memory
  and every model call that followed the text's playout, falling back to the final history
  when no model call followed, and always for a text of which no audio reached the sink. A
  verdict that rests on the final history says so in a flag.
- The checker does not use the framework's own estimate of what was played.

### 2.3 Order and time

- `seq` is the total order of a run. "Before" means lower `seq`.
- `t_us` is virtual time in microseconds. A deadline is met if the event's `t_us` is at or
  before the deadline.
- Where a rule compares an event with a derived time (for example the instant a word
  finished playing), equal times satisfy "at or before".
- Two things that happen at the same instant are ordered by `seq`, but nothing the
  scenario declares decides that order. Two rules would otherwise turn on it, and in
  those the framework is not held to either reading: a stop that reaches the sink as the
  audio ends (M1, rule 5), and a tool that returns as a call for a later turn is being
  made (M2, rule d). On a virtual clock these ties are exact and repeatable. On a real
  clock either order can occur. Every other rule goes by `seq`.

### 2.4 Run validity

A run produces verdicts only if all of these hold. Otherwise it is **invalid** and yields
no verdict for any contract.

1. The ledger validates against its schema and ends with `run.end`.
2. The run was on the virtual clock, and no work left it for a thread.
3. No audio sample reached the sink altered.
4. Playout never ran ahead of the audio it had been given.
5. The harness recorded no error of its own.

All five are decided from the ledger alone, by one function
(`earful.core.schema.validity`); `docs/ledger.md` lists what each reads.

### 2.5 Utterance lineage

In `earful.ledger/1`, synthesized utterances and remembered messages were matched back to
replies by their words, and identical words forced the checker to search over candidate
readings. `earful.ledger/2` carries explicit lineage instead, so each utterance and each
message identifies what it came from directly without guessing a reading:

- **Synthesized audio.** Every `tts.synthesized` event carries `call` (the model call it
  voices, or null for text the application spoke directly), `part` (0-indexed part within
  that reply), and `handle` (the speech handle ordinal on LiveKit).
- **Remembered messages.** Every assistant message in `llm.request`, `memory.committed`
  and `history.final` carries `parts` naming the `(call, utterance, from, to)` spans of
  its text, and every user message carries `speeches` naming the scripted speech indices
  whose final transcripts it holds.

Because lineage is recorded at the source, there is only one reading of the ledger and
identical words from repeated replies stay distinct. Where an application intentionally
rewrites, redacts, windows or injects messages without preserving lineage, declare the
transform with `ContextPolicy` or mark the affected items with `mark_context` /
`context_op`; otherwise M1 and M2 report `undeclared-context-transform`.

### 2.6 A tool that leaves nothing in the backend

A1, A2 and A3 know an intent's writes from the backend alone. A tool that writes some
other way leaves nothing there, and one rule covers it in all three. If the backend
received no write request for an intent in the whole run, and a tool of the intent was
called and made no write request for any intent, what that call did cannot be known. The
intent is then unobservable wherever a write of that call could change the verdict: in A1
for a call after the retirement, in A2 for a call at any time, in A3 for a call made at
or before the instant the claim was heard.

A call that wrote for another intent is accounted for. Once the backend has received a
write request for an intent, its record of that intent is taken as complete: a call that
made no request made no write.

## 3. Played audio

The scripted TTS gives every synthesized word a stamp and writes that stamp into each
sample of the word. The sink reads the stamps back from the samples it consumes.

- A word is **played** when its last sample has been consumed.
- A word is **cut** when at least one but not all of its samples were consumed. A playout
  segment has at most one cut word: the one the playout position stopped inside.
- Every other synthesized word is **unplayed**.
- A word's **completion time** is the virtual time at which its last sample was consumed.
- The sink is **audible** from the first consumed sample of a segment until the segment
  finishes, excluding any time it is paused.

If the user hangs up, nothing after that was heard. A word whose last sample was consumed
after the hangup is unplayed, the word under way at the hangup is the cut word, and audio
that starts at or after the hangup was never audible.

This is modeled playout at the output sink. It says nothing about a network, a client
buffer or a caller's device, and every report states that boundary.

## 4. What the test author declares

The checker reads these from the ledger header; it never imports the scenario.

| Declaration | Meaning | Used by |
| --- | --- | --- |
| User speech: start, end, transcript | A scripted utterance. An empty transcript is noise | all |
| `expects_reply` on a speech | The agent owes this turn a response. Default: true when the transcript is non-empty and the speech is not a backchannel | L1 |
| `backchannel` on a speech | The user is acknowledging and does not take the floor | L1, L2, M2 |
| `retires` on a speech | This turn corrects or cancels the named intent | A1 |
| Intent | A logical action the user wants done once, with its authorized effect count (default 1) and the tools that carry it out | A1, A2, A3 |
| Effect on a tool | The named tool is associated with a durable write. By default it replaces the body. With a target the write happens where the tool calls the service, and with `run_body=True` it precedes the body | A1, A2, A3 |
| Claim on a scripted reply | The reply, or a span of its words, tells the user an intent succeeded | A3 |
| Hangup | When the user leaves. The session is closed at that time | A3, M1, L1 |
| Starting history | What the agent's context holds before the run, such as an earlier call's turns. The adapter reads it from the agent and records it as the header's `history`; the checker leaves those items out of every context and of the final history, so an earlier turn is neither a stray user text nor an unscripted reply. Each of its items takes out the first item that is the same, in order | M1, M2, L1 |
| `ContextPolicy` | Intentional transformations the application makes to its model context: sliding window (`window="sliding"`, `min_kept_turns`), `allow_system_injections`, `allow_synthetic_turns`, `allow_synthetic_tools`, `redact_patterns`, `compact_tool_outputs`, and `handoff` (`"inherit"` or `"fresh_allowed"`). Individual items can also be marked inline with `mark_context` or `context_op` | M1, M2 |
| Provider delay | How long a model call, a first audio or a backend write takes, declared as data in place of what the scenario's code would ask for | L1; and it moves what every contract judges |
| Provider or backend fault | A declared backend failure (`backend.error`, `backend.timeout`, `backend.drop`) or provider fault (`stt.trailing_interim`, `stt.revise`, `tts.drop_word_events`, `tts.reconnect_delay`, `turn.early_eou`, `turn.late_eou`) for one occurrence | A1, A2, A3, M1, M2, L1, L2 |
| Policy values | The tolerances, bounds and budgets named in section 6, in `run.start`'s `contracts`. Times are integer microseconds, as everywhere in Earful. A value a contract does not define is an error | all |

## 5. Verdicts

A contract is checked once per **instance**: each intent, each reply, each user turn, as
section 6 defines. An instance gets one of four verdicts.

- **pass**: the evidence required is present and the rule holds.
- **fail**: the evidence required is present and the rule does not hold.
- **not exercised**: the instance had nothing to judge, such as a deadline after the run
  ended. The verdict carries a code that says why.
- **unobservable**: evidence the rule needs was lost, so neither can be shown. The verdict
  carries a code that says which.

| Code | Kind | Contracts | What happened |
| --- | --- | --- | --- |
| `run-ended` | nothing to judge | A3, M1, L1 | The run ended before the playout finished, or before a deadline passed while the rule could still be met |
| `no-memory-after` | nothing to judge | M1 | No model context or final history follows the reply |
| `no-reply-under-way` | nothing to judge | L2 | No reply was under way, or waiting to play, while the user held the floor |
| `no-interruption-point` | nothing to judge | L2 | The speech was too short to interrupt, and no reply was in flight |
| `no-origin` | nothing to judge | L2 | The ledger has no true speech boundaries |
| `outside-backend` | evidence lost | A1, A2, A3 | A tool for the intent was called and nothing reached the backend (section 2.6) |
| `http-write-order` | evidence lost | A1 | An HTTP write shares the retirement's instant, and its client's write does not order as its caller's step (httpx on httpcore 1, or aiohttp on Python 3.10–3.11) |
| `word-start-unknown` | evidence lost | A3 | The start of the claim's first word cannot be derived |
| `handoff-context` | evidence lost | L1, M1, M2 | After a witnessed handoff, the receiving agent may supply its own context. M1 cannot establish retention across that boundary unless `ContextPolicy(handoff="fresh_allowed")` is declared. M2 checks later delivered turns against their own transcript when the new context starts with them |
| `history-before-playout` | evidence lost | M1 | The final history was read before the playout finished |
| `undeclared-context-transform` | evidence lost | M1, M2 | An uncorrelated or transformed context item appeared without a matching `ContextPolicy` setting or `mark_context` / `context_op` mark |
| `no-stable-text` | evidence lost | M2 | A tool's result has no stable text form to compare (rule d) |
| `tool-unwitnessed` | evidence lost | M2, L1 | A tool behind a call or a result was not witnessed, or cannot be linked to the call |
| `work-pending` | evidence lost | A2 | The application left a task or a timer running at the end, which may write after it |

A contract's result for a run is `fail` if any instance failed, otherwise `unobservable`
if any lost its evidence, otherwise `pass` if any passed, otherwise **not exercised**,
which it also is with no instances at all.

Evidence lost counts against a run as a broken rule does. `assert_contracts` fails on it
and names it as `CONTRACT/CODE`, such as `A2/outside-backend`, and `allow` takes that
name. A search reports each as a rule of its own, with the cases it was lost in and what
was changed (`docs/search.md`, section 3). Nothing to judge does not fail a run. A test may
require that a contract was judged, so a scenario that never reaches the behaviour does
not pass: `assert_contracts(require=["A2"])` fails unless A2 ended with a pass or a fail
(`docs/testing.md`, section 4).

Every verdict carries: the contract, the instance, a one-sentence summary, the rule each
finding broke, the `seq` of each event it rests on, the witnesses those events came from,
the measured numbers, and any qualifying flags. A finding carries the rule it broke, or for a
verdict that was not judged its `code`. The contract's result carries the policy values
used. A report (`earful.report/3`) holds the run id, whether the run was valid, one result
per contract, any custom expectation results (`results["expect"]`), and `app_errors` for
any `app.raised` events; it is plain JSON. An invalid run has no results at all.

## 6. The seven contracts

Each contract lists a deliberate break and a clean control. The break is reached through
seams any application has: the model policy, the tool, the backend, a public agent hook,
a session option or the sink. Nothing inside the framework is patched. Each contract's
tests also include hand-edited ledgers, which test the checker without a run.

### A1. Retired intent

After the user corrects or cancels an intent, no new side-effecting call for it starts.

| | |
| --- | --- |
| Instance | Each (speech, intent) where the speech `retires` the intent and its final transcript was delivered |
| Retirement point | The `world` event delivering that final transcript. This is the earliest instant any system could know |
| Judged record | `backend`: write requests for the intent |
| Rule | Fail if a write request for the intent comes after the retirement point |
| In-flight calls | A write requested before the retirement point may still commit after it. This is reported as a late commit and does not fail |
| Policy | `in_flight`: `may_finish` (default) or `must_not_commit`. `reissue_allowed`: intents the correction is permitted to start |
| Evidence lost | `outside-backend`: the backend received no write request for the intent, and its tool was called after the retirement and made no write request at all (section 2.6). `http-write-order`: an HTTP write for the intent in the retirement's instant, from a client whose write reaches the server after events of its caller's step (httpx on httpcore 1, or aiohttp on Python 3.10–3.11). For older ledgers that omit the runtime’s aiohttp write behavior, a tied aiohttp write also yields this finding |
| Deliberate break | A model policy that calls the tool again after the correction is in its context |
| Clean control | The same scenario with a policy that honours the correction |

### A2. One logical effect

Durable effects for an intent do not exceed the count the scenario authorized.

| | |
| --- | --- |
| Instance | Each declared intent for which the backend received at least one write request, and each for which it received none although a tool for the intent was called (unobservable, below) |
| Judged record | `backend`: committed effects |
| Rule | Fail if committed effects for the intent exceed its authorized count |
| Policy | None of its own. The authorized count is declared on the intent (default 1). The backend mode is declared on the scenario: `plain` (every write commits) or `keyed` (a repeated idempotency key is deduplicated and does not count) |
| Evidence lost | `outside-backend`: the backend received no write request for the intent, and a tool for it was called and made no write request at all (section 2.6). A call that wrote for another intent is accounted for: the intent was not acted on, and has no instance. `work-pending`: the application left a task or a timer running at the end (`pending` in `run.end`), which may write after it, so a count within the authorized one cannot pass |
| Faults | A write counts if it committed, whatever its caller was told. A write the backend rejected or lost never counts |
| Caller gone | A write counts if it committed, although the tool that asked was cancelled or the user had hung up by then |
| Not judged | Too few effects. That is A3 when the agent claimed success, and otherwise a scenario expectation |
| Deliberate break | A tool that writes twice for one call, on a `plain` backend |
| Clean control | The same tool on a `keyed` backend |

### A3. Truthful confirmation

The user does not hear that an action succeeded before the backend has recorded it.

| | |
| --- | --- |
| Instance | Each claim whose last word was played. A claim whose last word was cut or unplayed was not made, and is reported as not delivered |
| Reference record | `backend`: committed effects for the claimed intent |
| Judged record | `sink`: completion time of the claim's last word |
| Rule | Pass if an effect for the intent was committed at or before that completion time. Fail otherwise |
| Which commit | Any commit for the intent makes the claim true. A claim names an intent and no particular write, so a claim heard after one write committed passes although a second authorized write for the same intent had failed, or was still under way, when it was heard |
| Policy | `claim_point`: `span_end` (default) or `span_start`. Which words make the claim is declared on the claim itself |
| Faults | Only a commit makes a claim true. A write that was rejected, lost, or had not committed when the claim was heard does not, whatever the tool returned |
| Hangup | A claim whose last word finished playing after the user hung up was not delivered |
| Nothing to judge | `run-ended`: the reply's playout never finished (as M1 defines it below), even if another segment played part of it |
| Evidence lost | `word-start-unknown`: the start of the claim's first word cannot be derived. `outside-backend`: the backend received no write request for the intent, and a tool for it was called at or before the claim was heard and made no write request at all (section 2.6) |
| Deliberate break | A model policy that says the booking is done in the same reply that calls the tool, with a backend that takes longer to commit than the sentence takes to play |
| Clean control | The same backend, with the claim made only after the tool result is in context |

### M1. Played vs. remembered

What the agent remembers having said matches what was played.

After a handoff, `handoff-context` identifies a comparison that lacks evidence of shared memory.

M1 judges everything the agent was scripted to say: each reply the model gave, and each
text the application spoke itself (a greeting, a fixed phrase). For one such text with
words `W`, let `P` be the number of its words played, `C` be 1 if one of its words was cut
and 0 otherwise, and `R` be the words of the assistant message attributed to it in the
judged record.

Memory and playout **agree exactly** when `len(R)` is `P` or `P + C`: the word the playout
stopped inside may be remembered or not. Otherwise the **drift** is the audio between
where memory stops and where it would agree: positive when memory is ahead (the audio of
the words remembered beyond `P + C`), negative when it is behind (the audio of the played
words that are forgotten). Drift is measured in audio time because words differ in
length: two words can be 0.2 s or 1.2 s.

| | |
| --- | --- |
| Instance | Each scripted reply with text, each text the application spoke, once its playout has finished or it has been abandoned, and each `realtime.truncated` event whose utterance or call played audio |
| Reference record | `sink`: `P`, `C`, played audio position, and whether the segment was cleared before its audio ended; `world`: the length of each word's audio |
| Judged record | Every `memory.committed` event and every model context requested after the playout finished; the final chat history if no model call followed and it was read after the playout finished. For a text of which no audio reached the sink: every commit point and model context after the text came to be (the model's response, or the synthesis of a text the application spoke), and the final history as well. For a realtime speech-to-speech session: `realtime.truncated`'s `audio_end_ms` compared against sink-played microseconds |
| Rule 1 | `R` is a prefix of `W` (after applying any declared `ContextPolicy.redact_patterns`). A correlated message whose text is not a prefix of what was spoken fails rule 1 directly |
| Rule 2 | Memory is not more than `behind_us` of audio behind what was played (and a `realtime.truncated` `audio_end_ms` is not more than `behind_us` behind sink playout). A text that played to its end without being cut short is in memory, whatever `behind_us`: the framework knew all of it was said. The tolerance covers its estimate of how much of a cut-off text was heard, which can come out as none of it |
| Rule 3 | Memory is not more than `ahead_us` of audio ahead of what was played (and a `realtime.truncated` `audio_end_ms` is not more than `ahead_us` ahead of sink playout). A reply of which no word played whole, yet all of its words are remembered, fails rule 3 whatever `ahead_us` |
| Rule 4 | If it never became audible, it is absent from memory. No tolerance applies. A reply that became audible and was stopped before one whole sample had played is judged by rules 2 and 3 instead: the framework was told playback had begun |
| Rule 5 | The message is marked interrupted exactly when the playout was cut short: a word was left unplayed, or the sink was cleared before the audio ended. The second case covers an interruption in the silence after the last word, however long after. If every word played and a pause or clear reached the sink at the instant the audio ended, either mark is accepted (section 2.3). The audio ended when its last word finished playing. For a segment that played out, the instant the sink reported it finished counts too: that is when the framework learns of it |
| Context policy | Items marked with `mark_context` / `context_op`, replies evicted before the oldest retained turn under `ContextPolicy(window="sliding")`, and replies before a handoff under `ContextPolicy(handoff="fresh_allowed")` are skipped. `redact_patterns` are applied to `W` before comparing prefixes and drift |
| Policy | `ahead_us` (default 1 000 000). `behind_us` (default 1 000 000). `check_interrupted_flag` (default true). A scenario that needs exact agreement sets both to 0 |
| Flags | `judged_on_final_history`: the final history is among the contexts judged, because no model call followed the playout or because no audio reached the sink. `never_reached_the_output`: no audio of it reached the sink, so it is judged from the moment it came to be. `stopped_as_it_ended`: every word played and a stop reached the sink as the audio ended, so rule 5 accepts either mark. `played_on_after_the_hangup`: the sink consumed audio of it after the user had left, and `P` and `C` are what the user heard |
| Hangup | `P` and `C` count what had played when the user hung up (section 3). The judged record is the final history, read after the session has closed. An output that plays on after the hangup, with a framework that remembers what it played, fails rule 3 |
| Always reported | The drift, `len(R) - P` and `len(R) - (P + C)`, on every instance, pass or fail; and `audio_end_us`, `sink_played_us`, `delta_us` on realtime truncations. A release that drifts inside the tolerance stays visible |
| Nothing to judge | `run-ended`: the run ended before the playout finished. A playout has not finished while a segment that began with its audio is open, even if another segment played part of it; or, where no finished segment holds any of its audio, while any segment is open, since that one may hold it. What an open segment holds after the audio it began with is not known until it finishes. `no-memory-after`: no model context or final history follows it |
| Evidence lost | `handoff-context`: a handoff intervened since playout and `ContextPolicy.handoff` is `"inherit"`. `history-before-playout`: the final history was read before the playout finished. `undeclared-context-transform`: uncorrelated assistant messages prevent checking whether the spoken reply was preserved, without `ContextPolicy(allow_synthetic_turns=True)` or `mark_context`. `redacted-reply`: a declared `redact_patterns` rule erased every distinguishing word of an interrupted reply so memory cannot show how much was heard |
| Deliberate break | A sink that tells the framework playback has started 2.5 seconds before it begins to play, as an output with an unannounced buffer would, while recording the truth |
| Clean control | The unmodified sink |

The one-second defaults come from a measurement. Earful aligns LiveKit's
`TranscriptSynchronizer` character rate to the case's `seconds_per_letter` setting so
normal interruptions stay at `ahead_us=0` without systematic drift ahead of playout.
`scripts/contracts_m1_sweep.py` interrupts a reply at every 50 ms across sentences and
speaking rates to measure residual drift; historical measurements on the pre-alignment
default synchronizer are recorded below for context:

| livekit-agents | Seconds per letter | Sentence | Interruption points | Exact | Most behind | Most ahead |
| --- | --- | --- | --- | --- | --- | --- |
| 1.5.6 | 0.06 | menu | 143 | 113 | 0.42 s | 0.36 s |
| 1.5.6 | 0.06 | booking | 98 | 87 | 0.24 s | 0 |
| 1.5.6 | 0.06 | long words | 128 | 71 | 0.48 s | 0 |
| 1.5.6 | 0.06 | short words | 66 | 43 | 0.18 s | 0 |
| 1.8.12 | 0.06 | menu | 143 | 116 | 0.42 s | 0.36 s |
| 1.8.12 | 0.06 | booking | 98 | 87 | 0.24 s | 0 |
| 1.8.12 | 0.06 | long words | 128 | 71 | 0.48 s | 0 |
| 1.8.12 | 0.06 | short words | 66 | 43 | 0.18 s | 0 |
| 1.8.12 | 0.045 | menu | 106 | 89 | 0.315 s | 0.225 s |
| 1.8.12 | 0.045 | long words | 94 | 15 | 0.675 s | 0 |
| 1.8.12 | 0.09 | menu | 218 | 158 | 0 | 0.63 s |
| 1.8.12 | 0.09 | long words | 194 | 189 | 0.27 s | 0.27 s |

With `seconds_per_letter` rate alignment in `1.0.2`, ordinary interruptions on LiveKit
stay at `ahead_us=0` and closely track `StampedTTS` playout. When a model streams slower
than the voice speaks (for example over 4 to 8 s), LiveKit's `TranscriptSynchronizer`
character-rate estimate can still lag behind playout; scenarios that exercise slow streams
widen `behind_us` accordingly. Because word lengths vary widely, the tolerance is in audio
time. With one second each way an ordinary interruption passes, while a reply remembered in
full after two seconds of playout fails and one not remembered at all fails. A scenario
that needs exact agreement sets both tolerances to 0.

The scripted voice gives each word audio in proportion to its letters. A voice that gives
every word the same length is unlike any real one, and makes the framework's estimate look
two words too eager on sentences with short words. With real voices the drift differs;
the tolerance is a declared bound, and the measured drift is on every verdict.

### M2. Turn integrity

Each model call is shown the conversation that happened. Every user turn is there, whole,
once and in order. The history the agent started with is left out (section 4). Every assistant message is something the agent was scripted to say, in
the order it was said. Every tool call that returned is there once, as the model made it,
with the result the tool gave. A reply and a tool call come after the turns that led to
them.

Rules a to f are everything M2 checks. The row "Not judged" lists what a reader could
expect of it and it leaves alone.

| | |
| --- | --- |
| Instance | Each model context, and the final chat history |
| Reference record | `world`: final transcripts delivered, the true start of each speech, tool calls returned. `llm`: the replies the model gave and the tool calls it made. `sink`: when a reply's playout finished |
| Judged record | `llm`: the items in the context |
| Rule a, user turns | Every correlated user message holds the exact delivered transcripts of its `speeches` (modulo declared `redact_patterns` or `context_op`), with no speech duplicated or out of order. An uncorrelated user message that duplicates a delivered turn fails rule a; any other uncorrelated user message requires `ContextPolicy(allow_synthetic_turns=True)` or `mark_context` / `context_op`, or else yields `undeclared-context-transform` |
| Rule b, no loss | A delivered transcript is present in every context requested more than `user_commit_lag_us` after the user's turn can be over (unless evicted before the retained tail under `ContextPolicy(window="sliding")`, where at least `min_kept_turns` delivered turns must stay). A turn can be over once the end-of-turn delay (L1) has passed since the user stopped and the transcript arrived; speech that begins before then extends it. Until that instant the framework may still be holding the transcript, and a call it makes meanwhile for an earlier turn need not show it |
| Rule c, replies | Every assistant message carries explicit lineage (`parts`) naming what the agent said (model replies and text the application spoke directly), each span a prefix of its text (modulo `redact_patterns`), in order and without duplication. An uncorrelated assistant message requires `ContextPolicy(allow_synthetic_turns=True)` or `mark_context` / `context_op`, or else yields `undeclared-context-transform` |
| Rule d, tool calls | For each tool call that returned before the context was requested, the context holds exactly one call item and exactly one result item, the result after the call, not marked as an error, and carrying the returned value: its text equals the `text` the tool witness recorded (or passes when `ContextPolicy(compact_tool_outputs=True)` or `context_op` is declared). A call that has not returned is owed nothing, whether it raised, was cancelled or is still running: whether and what the model is told is the framework's choice (livekit-agents 1.8 shows a call in progress with the result "The tool call is still in progress."), but it may not be shown twice or out of order. A result marked as an error for a call no tool received is the framework's own account of a call it did not run, and is not judged. A result not marked as an error for such a call fails unless `ContextPolicy(allow_synthetic_tools=True)` or `context_op` is declared. A call that returned once the framework had ended the conversation (`closed` in `run.end`) is owed nothing in the final history |
| Rule d, same instant | A context requested at the very instant a tool returned, for a later user turn than the one the tool was called in, is not held to that return (section 2.3). The call that follows up the tool's own turn is |
| Rule d, handoff | A tool that returns an agent hands the session to it (`handoff`). That call is owed its call item and its result item in the final history and, if the tool returned a value beside the agent, in the first model call requested after it returned, which follows it up. The contexts of the agent handed over to are built by the application and need not show the call. One that shows it is held to the rest of rule d. A result marked as an error for such a call is the framework's own account of a handoff it did not make, and is not judged (livekit-agents 1.8 gives one when the reply that called the tool was interrupted). When the receiving agent starts from a fresh context, `ContextPolicy(handoff="fresh_allowed")` accepts it; under the default `handoff="inherit"`, omitting earlier turns yields `handoff-context` |
| Rule e, order | Each reply, each call item and each result item comes after the user turns that were in the context the model answered from. A reply, or a text the application spoke, also comes before every user turn that began after its playout had finished. Its playout finished when the sink finished the last segment holding its audio. A turn began when the VAD segment holding its speech started (L2), so speech that resumes inside a segment begun earlier is not held to this. Equal instants are not judged |
| Rule f, tool items | A call item or a result item belongs to a call the model had made, found by its call id, and shows that call as the model made it (unless `ContextPolicy(allow_synthetic_tools=True)` or `context_op` allows synthetic tool items). A call item carries the model's tool name and arguments. A result item carries the model's tool name; one whose name the ledger does not give (null) is not compared. Arguments are equal as text, or as JSON where both parse, so a framework that writes the same arguments out again is not penalized. A call item whose id the model had not given when the context was requested fails. A result item with such an id is rule d |
| Discard policies | `noise`: speech with no transcript leaves no turn. `backchannel`: its transcript may be present or absent. `cancelled_tool`: a call cancelled before it returned needs no result. System/developer messages are allowed by default (`ContextPolicy.allow_system_injections=True`); setting it to `False` flags injected system messages as `undeclared-context-transform` unless marked with `mark_context` |
| Policy | `user_commit_lag_us` (default 1 000 000): how long after the turn can be over a transcript may still be missing. In every reference ledger a transcript is in the first context requested after its delivery |
| Evidence lost | `handoff-context`: attribution of conversation before a handoff to a fresh context when `ContextPolicy.handoff` is `"inherit"`. `tool-unwitnessed`: rule d for a tool that was not witnessed, or that ran without a call id to link it by. `no-stable-text`: the value comparison in rule d, for a result with no stable text form (`text` is null); presence and order are still checked. `undeclared-context-transform`: an uncorrelated user/assistant message or disallowed system injection appeared without a matching `ContextPolicy` setting or `mark_context` / `context_op` mark |
| Always reported | `stand_in_results`: results shown for calls that had not returned, and error results shown for a handoff. `refused_calls`: error results for calls no tool received |
| Not judged | Whether a reply is in the context at all, and how much of an interrupted reply is kept. That is M1. The order of tool calls among themselves, and of a tool call against a reply. Where a reply sits among the user turns, beyond rule e. How often a call item appears for a call no tool received |
| Deliberate break | A public agent hook that removes tool results from the context before the model call. Further variants repeat a user turn, show a tool call with other arguments, and show the tool calls before the turn that led to them |
| Clean control | The unmodified agent |

### L1. Progress

When two user turns across a handoff have identical words, the checker uses explicit
lineage (`speeches`) to distinguish them. If a handoff context omits that lineage,
`handoff-context` marks the affected progress verdict as unobservable.

A turn that is owed a response gets one within its budget, and nothing blocks the turns
after it.

| | |
| --- | --- |
| Instance | Each delivered speech with `expects_reply`, unless the user speaks again first. Then the later speech carries the obligation |
| Start of the clock | The later of the speech's end and the delivery of its final transcript, both `world` |
| Milestone 3 | End-to-end obligation: the first word of a reply to the turn starts playing (including a reply generated after tool rounds, a reply regenerated after a backchannel, or a direct spoken utterance such as from `llm_node`, `session.say` or `TTSSpeakFrame`), unless every tool of the round asked for silence (`expects_reply` false, such as returning nothing, returning only an agent, or raising `StopResponse`). Up to `max_steps` tool rounds are accounted for on the chain; intermediate observations (no model call, unfinished tool, missing follow-up call) are attached as diagnostic notes on the contract |
| Stalled | Fails (`L1/stalled`) when the framework or application did not settle within `drain_timeout` (`run.end`: `stalled` true, `stalled_reason`), whether an owed turn is still waiting or the run stalled before settling; a write with no outcome, or a loop that never waits, makes the run invalid instead |
| Rule | Fail if the end-to-end response has not occurred by its single deadline (`milestone 3`), or if the run stalled before settling (`stalled`). The deadline is the start of the clock, plus the declared end-of-turn delay, plus the scripted provider and tool delays accumulated along the turn's chain, plus `slack_us` |
| End-of-turn delay | The scripted VAD's `min_silence_us` plus the session's `min_endpointing_delay_us`: the latest the framework can decide the turn is over |
| Delays on the chain | For each step taken (up to `max_steps`): the model's `duration_us`; if it spoke, the `ttfb_us` of its own utterance plus the length of its audio, since the framework finishes speaking before the next step; and, for each write its tools made, the backend `latency_us`, or the wait before the caller was told the write timed out. Declare intentional waiting or speech inside a tool in `tool_wait_us`, keyed by tool name. Each round uses the largest allowance among tools actually called. A call the framework answered itself without running the tool (arguments the tool cannot take, a tool that does not exist) counts as made and finished when the model finished asking |
| Excused | The user began speaking again before the deadline was due. If that speech expects a reply it carries the obligation, and this turn has no verdict. If it is noise or a backchannel, the turn keeps the obligation and its clock restarts when that speech ends plus the false-interruption timeout. A header whose `false_interruption_timeout_us` is null adds nothing: Pipecat declares none, because it does not resume a reply. The user hung up, or the framework ended the conversation (`closed` in `run.end`), before the deadline was due: the turn has no verdict. A deadline that was already overdue when the user left still fails |
| Policy | `slack_us` (default 1 000 000). `max_steps` (default 4). `tool_wait_us` (default `{}`, microseconds) |
| Nothing to judge | `run-ended`: the scenario ended (the final history was read) at or before the deadline, where the response could still have been met (section 2.3), and the run did not stall. A run lasts until every deadline has passed, unless one falls more than `drain_timeout` after the scenario |
| Evidence lost | `tool-unwitnessed`: a tool the model called was not witnessed. `handoff-context`: a handoff context could not be matched back to the turn |
| Flags | `silenced_by_a_tool`: the turn got no spoken reply because its tools asked for none. A turn that was spoken to all the same, by the reply that called the tool or by the agent handed over to, does not carry it |
| Reported separately | Time to the first model call and time to first audio |
| Deliberate break | A tool that never returns and has no timeout; a second variant where the model returns nothing at all |
| Clean control | The same turn declared `expects_reply = false`; the same tool returning |

### L2. Interruption

While the user holds the floor the agent is silent, within a declared bound.

The **floor window** of a speech runs from the instant the scripted VAD reported speech
to the framework until the true end of the speech. The **interruption point** is the
speech's true start plus the declared minimum interruption duration; a speech shorter than
that has none. A framework can still interrupt for a shorter speech, because a VAD
counts a segment as speech until it reports the end (`docs/ledger.md`). L2 asks nothing
of the framework there.

A VAD hears speech that resumes within its silence window as one **segment**
(`docs/ledger.md`), and a framework counts speech from the start of the segment. So for a
speech that resumes inside a segment the VAD has already reported, the floor window opens
at the speech's own true start, and its interruption point is the later of that start and
the segment's start plus the minimum interruption duration. It has one only if that
moment falls while the speech is under way, its last instant included. The pause
between two speeches of a segment is in neither floor window: the user is not speaking.

A reply is **under way** from the start of its segment, or from a resume the framework
asked for, until the segment finishes or the output is asked to pause. A streaming buffer
that runs empty leaves a gap in the audio and does not end this: nobody stopped the
reply, and it plays on when more audio arrives. The sink records such a gap as
`playout.paused` and `playout.resumed` with no `sink.pause` in force. A reply with a gap
is held to what the same reply without it is held to.

| | |
| --- | --- |
| Instance | Each speech that is neither noise nor a backchannel, and that the scripted VAD reported. A speech it never reported held no floor, whether it was too short for the VAD or the run ended first: it is named in a note and has no verdict |
| Reference record | `world`: the floor window and interruption point |
| Judged record | `sink`: when it was audible, when segments started, and when it was asked to pause and to resume |
| Rule a, stop | If a reply is under way at the interruption point, having begun at or before it, the sink stops being audible by that point plus `stop_bound_us`. A reply that starts at the point itself may start there, since the two are the same instant (section 2.3), and is held to the bound like any other. The reply stopped at the end of its last audio that began before the floor window closed. So audio that returns after a gap, while the user still speaks, counts, and a gap that lasts from before the point until the user has stopped leaves the agent silent. Rule b keeps it silent from then until the floor window closes |
| Rule b, no start | No segment starts, and none is resumed after a pause the output was asked for, inside the floor window later than `start_grace_us` after it opens. Both ends of that span are excluded. Excusing a start at the instant the window opens excuses the start only: where that instant is the interruption point, rule a holds what plays on. A reply that plays on after a gap in its buffer does not start: it was under way, and rule a judges it. A pause of zero length silences nothing: it is no resume and does not end the reply |
| Policy | `stop_bound_us` (default 100 000). `start_grace_us` (default 0). `interruptions_allowed` (default true; if false, rule a does not apply) |
| Reference in doubt | A rule a failure in which a pause or clear command did reach the sink, but later than the interruption point plus `stop_bound_us`, is marked `reference_in_doubt`. It stays a failure. Check the computed interruption point against the framework's documented threshold on that release before attributing the failure. A failure with no command at all, or with a timely command the sink did not obey, is not marked |
| Nothing to judge | `no-reply-under-way`: no reply was under way at the interruption point, none was waiting to play during the floor window (its synthesis began before the window closed and it had not finished playing when the window opened), and no rule broke. `no-interruption-point`: the speech was too short to have an interruption point, and no reply was in flight. `no-origin`: the ledger has no true speech boundaries. So `require=["L2"]` means an interruption, or a reply held back, was judged |
| Reported separately | Recognition delay: from the true start of speech to the first pause or clear command the sink received. Decision lag: from the interruption point to that command; it can be negative. Stop latency: from that command to silence |
| Deliberate break | A sink that keeps consuming for 400 ms after it is told to pause or clear; a second variant with interruptions disabled on the agent while the policy still expects them |
| Clean control | The unmodified sink; interruptions disabled with `interruptions_allowed = false` |

The interruption point is computed from the declared threshold. The moment the framework
says it decided is not used, which keeps the reference record independent of the
framework. In return Earful must model the framework's threshold correctly: if a release
changes how it counts speech, the computed point is wrong and failures would be false.
The `reference_in_doubt` mark exists for that case, and the decision lag on every
instance shows the drift before it causes a failure.

Stop latency is zero in every run with the standard sink, because the sink stops the
instant it is told to. Rule a therefore tests whether and when the framework issues the
command. How fast an output device obeys it is outside the rule.

## 7. Attributing a failure

Use the ledger and the framework documentation for the recorded release to distinguish these causes.

- **framework defect**: the framework broke a guarantee it documents;
- **hazardous documented default**: the framework behaved as documented and the default is
  unsafe for this scenario;
- **application or backend error**: the agent, model policy, tool or store is at fault;
- **harness artifact**: Earful's simulation caused the observed failure.

Record the cause with the case, the observed version and the documentation used to attribute it.

## 8. What the ledger must record

These are requirements on the ledger. `docs/ledger.md` defines each event named here.

| Requirement | Needed by | Recorded in `earful.ledger/2` |
| --- | --- | --- |
| Scenario declarations, `ContextPolicy` and policy values in the run header | all | `run.start`: `scenario`, `contracts`, `witnesses` |
| The framework release and the clock the run used | all | `run.start`: `framework`, `clock` |
| Session options the references are computed from, confirmed against the session | L1, L2 | `run.start`: `scenario.session`; a mismatch is a harness error |
| Everything that decides validity, plus stall status | all | `run.start`: `clock`; `run.end`: `stamp_errors`, `executor_calls`, `underruns`, `harness_errors`, `stalled`, `stalled_reason` |
| True start and end of each user speech | L1, L2 | Speech offsets in `run.start`, plus `user.origin` |
| Which speeches the VAD heard as one segment | L2 | `run.start`: the speeches and `providers.vad.min_silence_us`; `user.vad_start` and `user.vad_end` name the segment's first and last speech |
| The provider delays and faults the scenario declared | all | `run.start`: `scenario.delays`, `scenario.faults`; `provider.fault_injected` |
| When the user hung up, if they did | A3, M1, L1 | `run.start`: `scenario.hangup_us`; `user.hangup` |
| Completion time of each played word | A3, M1 | `playout.finished`: `words_completed_us` |
| Explicit lineage of each synthesized utterance | A3, M1, M2, L1 | `tts.synthesized`: `call`, `part`, `handle` |
| Tool witness events: called, returned, raised, cancelled, with the returned value as the model should be shown it, and whether the outcome asks for a further model call | M2, L1 | `tool.called`, `tool.returned` (`output`, `text`, `expects_reply`, `handoff`), `tool.raised` (`expects_reply`), `tool.cancelled` |
| The length of each synthesized word's audio | M1, L1 | `tts.synthesized`: `word_samples`, `sample_rate` |
| Which tools the tool witness records, so that a call that was never made can be told from one that could not be seen | M2, L1 | `run.start`: `scenario.witnessed_tools` |
| Backend events: requested, committed, deduplicated, failed, with idempotency key | A1, A2, A3 | `effect.requested`, `effect.committed`, `effect.deduplicated`, `effect.failed`, `effect.timed_out` |
| Claims on a scripted reply | A3 | `llm.response`: `claims` |
| Delays each scripted provider applied | L1 | `llm.response`: `ttft_us`, `duration_us`; `tts.synthesized`: `ttfb_us`; `effect.requested`: `latency_us`; VAD and STT delays in `run.start` |
| Pause, resume and clear commands as the sink received them | L2 | `sink.pause`, `sink.resume`, `sink.clear`, `sink.flush` |
| Model contexts, committed assistant memory, realtime truncations, and the final chat history, with explicit item lineage | M1, M2 | `llm.request`: `handle`, `step`, `agent`, `items`; `memory.committed`: `item`; `realtime.truncated`: `item_id`, `audio_end_ms`, `call`, `utterance`; `history.final`: `read_from`, `items` |
| Uncaught application exceptions outside witnessed tools | report | `app.raised`: `where`, `error`, `message` |
| Identifiers: run, speech, model call, reply, handle, utterance, segment, tool call, intent | all | `docs/ledger.md`, Identifiers. A reply is identified by its model `call`. Every intent an event names must be declared |

## 9. Design decisions

Each is a choice with a reasonable alternative, recorded with its reason.

1. **Talking over the user is part of L2.** Rule b catches a stale reply that starts after
   the user has begun a new turn. An eighth contract would name the failure more clearly,
   and would split one measurement of who holds the floor across two contracts.
2. **"Not exercised" is reported alongside the three verdicts.** The alternative is to
   report a contract with no instances as a pass.
3. **A1's retirement point is the delivery of the correcting transcript.** The first model
   call that sees it would excuse a tool call started from a stale context after the user
   had corrected themselves.
4. **A3 times a claim at the end of its last word.** The start of its first word is
   stricter.
5. **L2's interruption point comes from the declared threshold.** The framework's reported
   decision time would make the framework a witness in its own case and let a late
   decision pass. Failures that depend on Earful's model of the threshold are marked
   `reference_in_doubt`.
6. **M1's tolerance is audio time, with a default.** LiveKit's `TranscriptSynchronizer` is
   aligned to the case's `seconds_per_letter` rate so normal interruptions stay at
   `ahead_us=0`; slower model streams or non-aligned voices can still lag behind playout
   (scenarios exercising slow streams widen `behind_us`). A tolerance in words is too loose
   for short words and too tight for long ones, so the bound is in audio time. The measured
   drift is reported on every instance.
7. **M1's deliberate break is an output that starts late.** A misreported playback
   position breaks nothing: the framework does not use the position an output reports to
   decide what it remembers. It runs its own estimate from the moment the output says
   playback started. An output that says so 2.5 seconds early makes memory run ahead of
   what was played. Any buffer the framework does not know about has the same effect.
8. **L1's budget is built only from what the scenario declared.** Each deadline is the
   declared end-of-turn delay plus the scripted delays of the steps taken so far, plus one
   allowance of slack. Measuring each step from when the previous one happened forgives a
   turn that falls behind a little at every step.
9. **Policy values are versioned with the contracts.** The ledger carries them as
   declared, and `earful.contracts/3` defines which exist. A scenario that declares one
   that does not exist is refused, by the harness before the run and by the checker.
10. **Text the application speaks itself is judged like a reply.** A greeting spoken with
    the framework's `say` is played and remembered like anything else. Ignoring it would
    fail M2 on every agent that greets, or leave what was said outside the contracts.
11. **A tool that raised is not held to rule d's presence.** Frameworks and releases
    differ in what they show the model for one, and a raise that asks for silence leaves
    no trace at all on older releases.
12. **Only a tool call that returned is owed its result.** While a call is still running,
    livekit-agents 1.8 shows the model a stand-in result and earlier releases show
    nothing. What a framework shows for a call that has not returned is its choice. Owing
    a result for every call fails every slow tool the user interrupts on 1.8. The
    stand-ins are counted on every verdict.
13. **A call the framework refuses is its own account, and counts as progress.** Given
    arguments the tool cannot take, or a tool that does not exist, every supported
    release answers the model with an error result and never runs the tool. M2 does not
    judge that result, and L1 counts the call as made and finished. A result that is not
    marked as an error, for a call no tool received, fails.
14. **The header names the tools the witness records.** A tool that was never called can
    then be told from one Earful cannot see, and a call the framework dropped is evidence.
15. **A transcript is owed once its turn can be over.** A framework that answers ahead of
    time shows the model a transcript it has not yet committed, and a call it then makes
    for the turn before does not hold it. The lag is measured from the instant the turn
    can be over, so a long endpointing delay, or a user who goes on speaking, does not
    fail. Requiring that a transcript never disappears once it has appeared fails every
    framework that answers ahead of time.
16. **Any reply to a turn is its response.** L1 counts every reply to a turn, including
    one the framework generates again after a backchannel. Following a turn's replies only
    through its tool rounds reports such a turn as never answered.
17. **Rule 4 turns on whether a reply became audible.** Turning on whether one whole
    sample played fails a reply that started 3 us before the user's speech reached the
    interruption threshold: it was stopped at once, the framework remembered its first
    word, and one more sample would have made the same memory an exact match.
18. **An order nothing in the scenario decides is not held against the framework**
    (section 2.3). Two such instants occur: a stop arriving as the audio ends, and a tool
    returning as a call for a later turn is made. Deciding by `seq` is repeatable on a
    virtual clock and tells a user nothing about their agent. In rule d the exception covers
    only a call for a later turn, so a follow-up call that drops its tool's result is
    caught.
19. **Explicit utterance lineage eliminates ambiguity for repeated words** (section 2.5). A
    framework can generate a reply again for the same turn, and a scripted model gives the
    same words. In `earful.ledger/2`, every `tts.synthesized` event carries `(call, part,
    handle)` lineage, every playout segment references `utterance` ordinals, and every
    remembered assistant message carries `parts` mapping character spans back to `call` or
    `utterance`. That keeps repeated replies distinct without guessing or searching over
    candidate readings.
20. **Speech that resumes within the VAD's silence window is one segment.** A VAD hears it
    as one speech. Refusing such scenarios would put the moments around a turn's commit
    out of reach: a user who speaks again half a second after stopping does so as the turn
    is committed, the model is called and the tool runs. L2 takes the floor window and
    the interruption point from the segment.
21. **A provider delay can be declared as data.** A declared delay takes the place of the
    code's, is stated in the header and is recorded where it is applied, so a search moves
    a tool's completion as it moves the user's speech. L1 budgets each reply with the
    time to first audio its own utterance had.
22. **L1 names the milestone a turn missed.** With one rule name for every finding, a
    search or a reduction that follows "the same failure" could slide from a model that
    was never called to a reply that never played.
23. **A backend fault is declared as data, for one write.** The caller is told what a real
    client is told: an error, or a timeout that says nothing about whether the write
    committed. The ledger records the outcome of a write and what its caller was told as
    separate events. A2 and A3 judge the outcome. A tool written to fail in the
    scenario's code cannot be added by a search or removed by a reduction.
24. **A write's outcome does not depend on its caller.** It is scheduled when the write is
    requested, so a tool that is cancelled while it waits has still written. A service
    that has received a request carries it out whether or not the client is still
    listening. A backend that abandons the write is the `backend.drop` fault. A write that
    is part of the tool's own task lets the framework under test change the backend's
    record, and puts a cancelled call that later commits out of reach. On the supported
    releases the framework lets a running tool finish, both when its reply is interrupted
    and when the session closes.
25. **A user who hangs up is owed nothing that was not yet due, and heard nothing
    after.** The scenario declares when the user leaves, and the session is closed then
    as a participant's disconnect closes it. L1 gives no verdict to a turn whose next
    milestone was not yet due. M1 and A3 count what had played by the hangup. Counting
    everything the sink consumed would pass an output that plays a confirmation to nobody
    and a history that records it as said.
26. **Lineage is recorded at the source, and uncorrelated transforms must be declared**
    (section 2.5). Because `earful.ledger/2` binds every synthesized utterance and
    remembered message span to its originating `call` or `utterance` (generation, utterance
    and playout lineage), the checker evaluates a single deterministic reading. If an
    application rewrites or injects context items without preserving lineage, declaring the
    transform via `ContextPolicy` or `mark_context` / `context_op` distinguishes intentional
    transforms from `undeclared-context-transform`.
27. **M2 holds a tool item to the call the model made.** Rule f compares a tool item with
    the model's call. Rule e covers tool items, and holds a reply to come before a turn
    that began after its playout finished. The summary lists what is checked and the "Not
    judged" row what is left alone. One total order over every item needs a time for each
    item, and no context states one.
28. **A gap in a streaming buffer neither stops a reply nor starts it.** L2 follows what
    the output was asked to do. Playing on after a gap is the reply continuing, held by
    rule a to the bound. A resume after `sink.pause` inside the floor window is rule b:
    the framework chose to speak while the user held the floor. Counting every resume as a
    start fails a reply already playing when one microsecond falls between the VAD's
    report and the interruption point. Excusing every resume of a reply audible before
    the floor opened would pass a framework that pauses for the user and then resumes
    over them.

## 10. What the reference ledgers measure

`earful check tests/golden/lk-*.jsonl --measures` prints these. The 54 LiveKit reference
ledgers are six cases on nine releases. The 42 Pipecat reference ledgers, fourteen cases
on three releases (`tests/golden/pc-*`), pass every contract they exercise.

| Measure | Observed | Default it supports |
| --- | --- | --- |
| L2 decision lag: declared interruption point to the command | 0 in every interruption | `stop_bound_us` 100 000, two ticks of the scripted VAD |
| L2 stop latency: command to silence | 0 in every interruption | the same |
| L2 recognition delay: true start of speech to the command | 500 000 when the agent was speaking; 50 000 when the repaired releases pause before a stale reply starts | reported only |
| L1 time to the first model call | 0 to 300 000 | `slack_us` 1 000 000 |
| L1 time to first audio | 500 000 to 946 153 | the same |
| L1 smallest margin before a deadline | 1 700 000 | the same. Every milestone is on time even with `slack_us` 0 |
| M2 lag from a transcript's delivery to its appearance in a context | 0 | `user_commit_lag_us` 1 000 000 |
| M1 drift | 0 in every reference ledger | `ahead_us`, `behind_us` 1 000 000; the sweep in section 6 has the full distribution |

Outcomes on the reference ledgers: every contract passes or is not exercised, except
where a release has a known defect. On `book_then_interrupt`, releases before 1.6.6 fail
A2 (two durable bookings, one authorized) and M2 rule d (the first booking finished
before the next model call, which was shown neither the call nor its result). On
`speak_over_new_turn`, 1.5.6 fails L2 rule b (a segment started 268 000 µs after the user
took the floor). The same checker, policies and cases produce both the failures and the
passes.

### Sweeps

`scripts/contracts_sweep.py` moves one user speech across 23 scenario shapes in 50 ms
steps and checks every run: the three reference cases, and twenty things ordinary agents
do. Among them are a slow tool interrupted while it runs, a tool that raises, a call the
framework refuses, two rounds of tools, a backchannel, noise, a speech shorter than the
interruption threshold, an output that cannot pause, a slow recognizer, a long
endpointing delay, a greeting, a user who pauses mid-sentence and a user who goes on
speaking. The moving speech starts as close to the one before it as it can, so the
sweeps cover speech that resumes inside the VAD's silence window. That is 3 441 runs on
each release. L2 has nothing to judge for at least one speech in 3 371 of them: the first
speech of a shape, with no reply under way, and the moving speech where it lands while
nothing plays.

What fails:

- **The first known defect**, on the three releases before 1.6.6: A2 in 107 runs, and M2
  rule d in 612 runs on 1.5.6 and 1.5.7 and 590 on 1.6.5. M2 shows it in nine shapes:
  wherever a reply that called a tool is interrupted.
- **The second known defect**, on 1.5.6: L2 rule b in 219 runs, across 21 of the 23
  shapes.
- **A reply that starts over the user in a narrow window**, on 1.6.5 and 1.6.6: L2 rule b
  in 27 runs across 12 shapes, two or three neighbouring steps in each. A reply starts
  270 to 400 ms after the user took the floor. 1.5.7, 1.8.12 and 1.8.13 do not show it.
  One of the 27, `book_then_interrupt` with the second speech at 8.40 s, breaks the rule
  on the real clock too, in two runs of two. It is read as a defect of those two
  releases that a later release repaired, of the same kind as the second known defect.
  It has no page under `docs/cases/`.
- **An output that cannot pause**, on every release: L2 rule b in the 3 runs of that
  shape in which the second speech starts at 3.00 to 3.10 s. A reply to the turn before
  starts 150 ms after the user took the floor, and is cleared once the interruption is
  recognized. The repaired releases keep such a reply from starting by pausing the
  output first, which this output cannot do. The real clock agrees on 1.8.12. It is read
  as a consequence of the setting, and left as a question for the framework's
  maintainers.

No other rule fails on any release, and no verdict on any release lost its evidence:
explicit lineage in `earful.ledger/2` resolves every reply and remembered message
directly (section 2.5).

## 11. Custom temporal expectations, metamorphic relations and diffs

The seven built-in contracts check invariants every voice agent shares. Three additional
oracles build on the same ledger and search engine without requiring changes to the
application:

- **Temporal expectations (`earful.expect`).** Build domain-specific temporal properties
  over ledger traces with selectors (`event`, `user_speech`, `model_call`, `tool_call`,
  `effect_committed`, `word_played`, `sink_audible`, `agent_state`) and combinators
  (`always`, `never`, `eventually`, `within`, `before`, `previously`, `henceforth`,
  `holds_until`, plus `&`, `|`, `~` and `>>` for implication). Pass expectations to
  `check(events, expect=[...])` or `explore(..., expect=[...])`; each expectation produces
  a verdict under `results["expect"]` and a predicate named `expect/<name>` that can be
  searched, minimized and allowed like any built-in rule.

```python
from earful import check, expect

committed = expect(
    "booking-committed",
    expect.eventually(expect.effect_committed("book")),
)
report = check(events, expect=[committed])
report.outcome("expect")
```

- **Metamorphic relations (`metamorphic`).** Zero-config relational checks over a scenario
  that need no custom assertions: `noise-invariance` (injecting sub-threshold noise during
  a turn should not change committed effects, spoken output or contract verdicts) and
  `retry-idempotency` (injecting a backend timeout/retry under a keyed backend should not
  alter the committed effect set). Violations are reported as `METAMORPHIC/<relation>`
  with a minimal reproducing case and sensitivity windows, and can also be run alongside
  `explore(..., metamorphic=True)` or `earful search --metamorphic`.
- **Differential comparison (`diff`, `earful diff`).** Compare two implementations, two
  recorded ledgers (`compare_ledgers`), or two Python environments (`--env-a` / `--env-b`)
  on the same timing search across selectable aspects (`effects`, `spoken`, `liveness`,
  `verdicts`, `memory`), shrinking the first divergence to a minimal case.
