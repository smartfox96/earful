---
name: earful
description: Scaffold, write, and debug Earful tests for Python voice agents using LiveKit Agents or Pipecat. Use for timing, interruptions, durable tool writes, or an Earful report.
---

# Earful tests for a voice agent

Earful runs the real framework on a virtual clock against a scripted user, model, voice
and backend, checks seven contracts on what happened, and searches nearby timings and
backend faults for a run that breaks one. Scripted runs and cassette replay need no network, API key or audio device.
On LiveKit it runs the real `AgentSession`; on Pipecat, the bot's pipeline. A Pipecat bot
is written as the LiveKit agent is, with the differences in "A Pipecat bot" below.

Install `pip install "earful[livekit]"` or `pip install "earful[pipecat]"` in the project's
test environment. Add `.earful/` to `.gitignore`.

## Fastest path for an existing production agent

1. Read the entrypoint and its tools. Scaffold a case that runs the existing
   entrypoint through Earful's in-memory room or transport.

   ```bash
   earful init path/to/agent.py:entrypoint -o test_agent.py
   # For Pipecat, use bot.py:run_bot in place of path/to/agent.py:entrypoint.
   ```

2. Declare the calls you see in the application. Use `HttpRoute` for async HTTP.
   A route with `intent=` models a durable write. A read or startup telemetry route
   can return a fixture with `response=`. Use
   `Effect("intent", target="myapp.services:Client.write", key=...)` for an async SDK
   or database method called by a tool. Use `Effect("intent", run_body=True)` to
   record a write and then exercise a tool that updates local state.
   Set `allow_daemon_threads=True` only for passive daemon threads whose work the
   test does not observe. Use `allow_app_errors=(...)` for a specific, understood
   exception, such as an expected shutdown error.
3. Write a `ScriptedModel` for an offline run. To use real model replies, configure
   `RecordedModel` and run `earful record` once to create the cassette. Write the
   conversation with `Turn` and use `Turn(..., barge_in=0.4)` for an interruption.
   Run `pytest test_agent.py --earful-preset=quick`. Inspect the HTML report saved
   under `.earful/` if a failure occurs.

## The shape of a test

```python
from earful.livekit import Case, Effect, ScriptedModel, UserSpeech
from earful.livekit import tool_failed, tool_succeeded, user_ever_said

from myapp.agent import SupportAgent  # the agent as the application ships it

model = (
    ScriptedModel()
    .when(tool_succeeded(), say="Your refund is on its way.", claims=["refund"])
    .when(tool_failed(), say="Sorry, I could not do that.")
    .when(user_ever_said("refund"), say="One moment.", call=("issue_refund", {"order": "A1"}))
    .otherwise(say="How can I help?")
)


def refund() -> Case:  # top level of the module, so a search can use worker processes
    return Case(
        name="refund",
        agent=SupportAgent,  # a class or a zero-argument function; built anew for each run
        effects={"issue_refund": Effect("refund")},
        speeches=[UserSpeech(start=0.5, end=2.5, transcript="I want a refund for order A1.")],
        policy=model,
    )


def test_as_written(earful):
    earful.run(refund).assert_contracts()


def test_every_timing_and_fault_near_it(earful):
    earful.explore(refund).assert_contracts()
```

For an existing worker, run `earful init agent.py:entrypoint -o test_refund.py`.
Pass the application's startup hook with `prewarm=` if it prepares job data.
This example allows the named cleanup error and permits daemon threads used by the app.
Choose those options from observed startup and shutdown behavior.

```python
from earful.livekit import Case, HttpRoute, RecordedModel, Turn
from agent import entrypoint, prewarm


def refund():
    return Case(
        name="refund",
        entrypoint=entrypoint,
        prewarm=prewarm,
        allow_app_errors=("cleanup already complete",),
        allow_daemon_threads=True,
        http=[HttpRoute("POST", "/refunds", intent="refund", response={"accepted": True})],
        speeches=[
            Turn("Refund order A1, please."),
            Turn("Wait, cancel that refund.", barge_in=0.4, retires=("refund",)),
        ],
        policy=RecordedModel("refund.cassette.json"),
    )


def test_refund(earful):
    earful.explore(refund, preset="quick").assert_contracts()
```

```bash
earful record test_refund:refund
earful search test_refund:refund --quick
pytest --earful-preset=quick
```

Recording calibrates each sequential `Turn` against the preceding live reply.
Each distinct model context is sent once during the recording. Use `barge_in=0.4`
when the conversation calls for an interruption.

Run it with `pytest`. `earful` is a pytest fixture the package installs. Without pytest,
`from earful.livekit import run, explore` are the same calls.

`earful init module:Class` writes a file of this shape from the agent's own tools, with
a scripted conversation that requires L1. Add `--write TOOL` for a durable write you
know the application makes. The generated retry test then requires A2, A3 and L1.

## Rules for writing one

1. **Sync pytest functions only.** Write `def test_...(earful):` — never `async def test_...(earful):`, even in repositories with `asyncio_mode = "auto"`. Earful runs its own virtual-time event loop inside each `earful.run` / `earful.explore` call.
2. **Read the agent first.** Use its real tool names and argument names in `call=` and
   `effects=`. A scenario whose `Case.intents` or `HttpRoute.tools` names a tool the agent
   does not have is refused; an unknown tool name in `Case.effects` is reported in
   `run.end`'s unapplied list (and triggers a warning from `run()`), not refused pre-run.
3. **Update `REQUIRED = [...]` after `earful init`.** `earful init` without `--write` sets
   `REQUIRED = ["L1"]`. Once you declare writes, claims, or barge-in turns, update
   `REQUIRED = [...]` / `require=` to include `"A2"` (durable writes), `"A3"` (claims), and
   `"L2"` (barge-in interruptions).
4. **The model is scripted.** Rules are tried in order and the first that holds replies,
   so put the rule for a later state (a tool result) before the rule for an earlier one
   (what the user said). Always end with `.otherwise(...)`: a context no rule matches
   makes the run invalid. Conditions: `user_said`, `user_ever_said`, `tool_returned`,
   `tool_succeeded`, `tool_failed`, combined with `&`, `|`, `~`, or any function of the
   `Context`. For `RecordedModel`, set `OPENAI_API_KEY=...` (or pass `--api-key` to
   `earful record`), optionally supply `fallback=ScriptedModel()...` for unrecorded
   contexts during search, and pass `claims=...` so A3 can judge live replies.
5. **Every durable write must reach Earful's backend**, or contracts A1 to A3 have
   nothing to judge. Pick one way for each tool that writes:
   - **Async HTTP (`HttpRoute`):** intercepts async aiohttp, `httpx.AsyncClient`, and
     `httpx2` (sync requests, gRPC, and WebSockets must use `Effect(target=...)` or
     `Effect`). Every async HTTP call made during the run — including startup auth or
     config fetches — needs a matching `HttpRoute`. URL patterns match scheme + host +
     path without `?query` (inspect `req.query` inside `response=` or `key=`).
     `HttpRoute` reads `Idempotency-Key` by default and needs `Case(backend_mode="keyed")`
     to deduplicate POST/PATCH retries. Keep client timeouts shorter than
     `Case.drain_timeout`, or `backend.stall` faults will surface `L1/stalled`.
   - **Async service helper (`Effect(target=...)`):** use
     `Effect("intent", target="pkg.mod:Client.write", key=..., result=...)` so the real
     tool body runs as written. By default the stand-in returns the receipt string `"R1"`
     unless `result=lambda receipt, args: ...` is provided; the arguments dict in `key=`,
     `payload=`, and `result=` binds to **`Client.write`'s parameters** (excluding
     self/cls), not the tool's parameters.
   - **Local state updates (`Effect(run_body=True)`):** Earful records the write before
     the tool body runs. Keep the body's work local.
   - **Body replacement (`Effect("intent")`):** Earful replaces the entire tool body with
     one durable write.
   - **Injected fake service:** if the agent accepts a service argument, pass a stand-in
     whose method does `return await effect("intent", payload)` (`from earful import effect`),
     declare `intents=[Intent("intent")]`, and construct `agent=lambda: SupportAgent(FakeService())`.
6. **`claims=["intent"]`** goes on a reply that tells the user the write succeeded.
   Leave it off a reply that only says the agent is trying.
7. **Times and `Turn(..., barge_in=...)`.** `UserSpeech` times are seconds from the first
   audio frame and must not overlap. `Turn(..., barge_in=0.4)` anchors on the first
   playout after the prior turn (including tool filler speech), and the reply must last
   longer than `barge_in + min_interruption_duration` to trigger an interruption.
8. **Never call a real service, model or network** from a scenario. Tool bodies that do
   must be declared as effects, HTTP routes, or handed a stand-in.
9. **Unmodified entrypoints and realtime speech-to-speech:** pass `entrypoint=` to `Case`
   instead of `agent=` — e.g. `Case(name="refund", entrypoint=my_entrypoint)` or a
   `"module:entrypoint"` string — to run your real LiveKit entrypoint function inside an
   in-memory room and job context. Earful substitutes STT, LLM, TTS, VAD, turn detectors
   and LiveKit RealtimeModel sessions in place and checks realtime truncations under M1.
10. **Intentional context transformations:** if the agent trims history, redacts text,
    injects synthetic turns or starts fresh on handoff, pass `ContextPolicy` on `Case`
    (such as `context_policy=ContextPolicy(window="sliding", min_kept_turns=2)` or
    `ContextPolicy(handoff="fresh_allowed")`) or annotate edited items inline with
    `mark_context` / `context_op`, so M1 and M2 do not report
    `M1/undeclared-context-transform` or `M2/undeclared-context-transform`.
11. **Custom temporal expectations, provider faults, metamorphic checks and diffs:**
    - Build trace rules with `expect` (for example
      `expect("refund-done", expect.eventually(expect.effect_committed("refund")))`) and
      pass `expect=[...]` to `check` or `explore`.
    - Inject STT, LLM, TTS, end-of-turn and lifecycle faults (`llm.stall`,
      `llm.cancelled_stream`, `llm.tool_only`, `tts.burst`, `tts.stall`,
      `user.mid_speech_hangup`, `client.duplicate_write`, `session.close_with_write_pending`)
      with `explore(refund, fault_profile="all")` (or `--fault-profile providers` /
      `--fault-profile lifecycle` / `--fault-profile all`). Adjust voice chunk pacing with
      `tts_synthesis_rate=` on `Case` (default `2.0`).
    - Run zero-config `noise-invariance` and `retry-idempotency` checks with
      `metamorphic(refund)` or `explore(refund, metamorphic=True)`.
    - Compare two scenarios, two ledgers or two Python environments with
      `diff(old_refund, new_refund)` or `earful diff module:old module:new`.

`Effect("intent", key=lambda args: f"refund-{args['order']}")` sends an idempotency
key; with `Case(backend_mode="keyed")` the backend then honours it.

## A Pipecat bot

Start from a running pipeline with `earful init path/to/07-function-calling.py:run_bot`.
The generated case takes the coroutine as `entrypoint=` and uses `Turn` for the caller.
For a synchronous bot that receives the model service, use the factory form below.

Install: `pip install "earful[pipecat]"`, on Python 3.11 or later.

```python
from pipecat.processors.aggregators.llm_context import LLMContext

from earful import effect
from earful.pipecat import Case, Intent, ScriptedModel, UserSpeech
from earful.pipecat import tool_failed, tool_succeeded, user_ever_said

from mybot.bot import register_functions  # how the application sets up its model service


class FakeReservations:  # stands in for the service a function books with
    async def create(self, party_size: int) -> str:
        return await effect("book-table", {"party_size": party_size})


def bot(llm):
    register_functions(llm, FakeReservations())  # llm.register_function(...), as the bot does
    return LLMContext()  # a fresh context for each run


model = (
    ScriptedModel()
    .when(tool_succeeded(), say="Your table is booked.", claims=["book-table"])
    .when(tool_failed(), say="Sorry, I could not book that.")
    .when(user_ever_said("table"), say="One moment.", call=("create_reservation", {"party_size": 4}))
    .otherwise(say="How can I help?")
)


def booking() -> Case:
    return Case(
        name="booking",
        bot=bot,
        speeches=[UserSpeech(start=0.5, end=2.5, transcript="A table for four, please.")],
        policy=model,
        intents=[Intent("book-table")],
    )


def test_as_written(earful):
    earful.run(booking).assert_contracts()


def test_every_timing_and_fault_near_it(earful):
    # This bot discards the conversation context when the caller hangs up.
    earful.explore(booking).assert_contracts(allow=["M2/rule d", "M1/rule 4", "M1/rule 5"])
```

1. **`bot(llm)` registers the bot's functions** on the model service Earful hands it, as
   the application does, and returns a fresh `LLMContext()`. Register every function
   there: one registered later, by a function or a processor, makes the run invalid.
   `effects={"create_reservation": Effect("book-table")}` stands in for a function's body,
   as on LiveKit.
2. **Your own processors** go in `pipeline=`, a function `pipeline(ends)` that returns
   the processors in order: `ends.input`, `ends.stt`, a user context aggregator built on
   `ends.context`, `ends.llm`, yours, `ends.tts`, `ends.output`, and an assistant context
   aggregator. Declare `user_speech_timeout` and `user_turn_stop_timeout` on the case as
   that pipeline uses them.
3. **Unmodified entrypoints and realtime:** pass `entrypoint=` instead of `bot=` (an async
   `run_bot(transport, runner_args)` function or `"module:run_bot"` string, with optional
   `runner_args_body` and `session_id`) to run your real Pipecat entrypoint inside an
   in-memory transport. In `entrypoint=` mode Earful fires connect and RTVI handlers and
   virtualizes STT, LLM, TTS, VAD processors, turn analyzers and OpenAIRealtimeLLMService
   in place. In direct `bot=` / `pipeline=` mode, real services/transports, VAD analyzers
   or processors, turn models, non-standard turn strategies and threads are refused in one
   line before the run. Use `Case(entrypoint=...)` to virtualize the providers in place.
4. **Memory after a hangup.** M2 rule d can show a finished tool whose call and result
   never reached the context. Scripted Pipecat bots emit word timestamps by default.
   A hangup at a word start can leave a word in memory before it was audible (M1 rule 4)
   or mark a reply complete inside its final word (M1 rule 5). With
   `tts_word_timestamps=False`, interrupted sentence text can be lost (M1 rule 2).
   Allow individual rules only when the application discards the context after the call.
5. **Context policy, expectations, metamorphic and diff** work identically via
   `ContextPolicy`, `mark_context`, `expect`, `metamorphic` and `diff` imported from
   `earful.pipecat`.

Guide: https://github.com/smartfox96/earful/blob/main/docs/pipecat.md

## Reading a failure

`assert_contracts()` raises `ContractFailure` with the canonical ID and a failure label.
Use the ID in `allow=` or `--keep`.

| Rule | Failure label |
| --- | --- |
| `A1/rule` | Write after cancellation |
| `A2/rule` | Duplicate side effect |
| `A3/rule` | Uncommitted confirmation |
| `M1/rule 2` | Heard speech missing from memory |
| `M1/rule 4` | Unheard speech in memory |
| `M2/rule b` | Dropped user turn |
| `M2/rule d` | Missing or altered tool result in context |
| `L1/milestone 3` | No reply within time budget |
| `L1/stalled` | Session stalled before settling |
| `L2/rule a` | Slow barge-in stop |
| `L2/rule b` | Spoke over user turn |
| `A2/outside-backend` | Tool wrote outside backend |

A failing pytest `earful` test writes each run's ledger and `.earful/<test>/*.html` report
automatically, and the failure output prints their paths. From the CLI, `earful search`
saves a reproducing bundle with `--keep RULE --out DIR` and renders HTML with
`earful report DIR` (or `earful report ledger.jsonl`). A failed metamorphic relation saves
its case and ledger; a divergent diff saves the shared input and a ledger and report for
each implementation. Open the HTML report to inspect the timeline. A search failure also
names what was changed to reach it, such as `backend.timeout 1`: the first backend write
timed out for its caller. The fix belongs in the agent, unless the scenario declared
something untrue. `assert_contracts(allow=["L2/rule b"])` lets one named rule break.

A contract the run never reached is reported as not exercised and does not fail. Name the contracts
a test is about, and it fails unless each got a pass or a fail:
`assert_contracts(require=["A2", "A3"])`. Evidence lost, such as a tool that writes outside
Earful's backend, fails the run as a broken rule does, and
`assert_contracts(allow=["A2/outside-backend"])` lets it.

`earful run module:function`, `earful search module:function` and
`earful diff module:a module:b` do the same from the command line. CLI exit codes:
`0` clean, `1` contract failure (or divergence), `2` scenario/argument refused, `3` no
verdict / invalid evidence (such as `app.raised` or an unmatched model context), `4`
internal Earful error. An `InvalidRun` is a fault in the scenario or an uncaught
application error, not a contract verdict.

Full guide: https://github.com/smartfox96/earful/blob/main/docs/testing.md
