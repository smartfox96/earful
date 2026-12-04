# Voice application and incident measurements

On 2026-12-04, 14 of the 20 frozen applications produced valid entrypoint evidence on both tested releases. Thirteen produced a model response in those runs. Earful generated first tests for 12 applications. Ten passed the generated conversation and seven also passed its timing search on both releases. Three of ten archived incidents and three of ten newly selected incidents met the reproduction criteria.

## Method

The application selection keeps the repositories, revisions, and order frozen at `848e8dd`. LiveKit contributed six official examples in repository or README order and six qualifying third-party agents in star order. Pipecat contributed four official examples covering function calling, a conventional bot, realtime, and Flows, and four qualifying third-party applications. The Pipecat examples from the main repository used `7cf75afc37f3` for 1.16.0 and `8c78a5403870` for 1.17.0.

Runs used Python 3.13.12 on macOS arm64, a scratch home, an empty inherited environment, disabled dotenv, and dummy credentials. External socket connections were blocked. LiveKit ran on 1.8.13 and 1.9.1, and Pipecat ran on 1.16.0 and 1.17.0. The application sources stayed unmodified. The table identifies startup shims beyond normal job metadata and `HttpRoute` declarations.

Each conversation used `Case(entrypoint=...)`, scripted participants, the built-in contracts, and an `expect` check for a model response. `ContextPolicy(allow_synthetic_turns=True)` let applications initiate a dialogue through their own context updates. The substitutions in the table are from `run.start`. The first-test check ran both tests in each generated file against the selected class, factory or coroutine. The 40 application/release checks include four version-gate checks for the two applications pinned to unsupported releases. The incident rerun exercised a trigger and control on each of two releases per incident (80 baseline runs).

## Applications

| Application at its measured revision | Entrypoint evidence | First test |
| --- | --- | --- |
| O1 · livekit-examples/agent-starter-python · `381ac11180` | Judged on both releases with the process executor type available during prewarm and daemon threads allowed. Substituted the agent LLM and the session STT, TTS and turn detector. | Generated a session wrapper for `Assistant` with its own LLM. Both tests passed. |
| O2 · livekit-examples/outbound-caller-python · `608f4c7055` | Judged on both releases. The real `confirm_appointment` tool returned its confirmation. Supplying dial metadata, a startup inference handle, and local turn-detector language metadata let Earful substitute the LLM, STT, TTS, VAD, and detector. | Generated from `OutboundCaller`. Both tests passed. |
| O3 · livekit-examples/gemini-playground · `464ba79caa` | Substituted Google's realtime model on both releases. The app registered its RPC handler using the virtual participant's decorator and produced a reply with the supplied participant metadata. | Generated from `PlaygroundAgent`. Both tests passed. |
| O4 · livekit/agents, homepage/livekit-expert · `9ce5a1e151` | Judged on both releases with a prewarm check on the process executor type and daemon threads allowed. The application greeted the caller and responded to the user turn. | Generated a session wrapper for `Assistant` with its own LLM. Both tests passed. |
| O5 · livekit/agents, warm-transfer · `9ce5a1e151` | Judged on both releases with its LLM, STT, and TTS substituted. The test asked for help and did not request a SIP transfer. | Generated from `SIPSupportAgent`. Both tests passed. |
| O6 · livekit/agents, drive_thru · `9ce5a1e151` | The background audio player called `is_fake_job()` and published its track on both releases. The application produced a model response, but background audio processing left the virtual clock on worker threads. Both runs were invalid. | The default `DriveThruAgent(userdata=None)` raised `'NoneType' object has no attribute 'drink_items'`. |
| T1 · ShayneP/local-voice-ai · `30d5ee17bb` | Judged on both releases. The original prewarm hook, a startup inference handle, and local turn-detector language metadata let the app reach startup. Earful substituted Nemotron STT, the LLM, TTS, VAD, and turn detector. The real multiplication tool ran. | Generated from `Assistant`. Both tests passed. |
| T2 · YeJe-cpu/talk-to-fengge · `61f55d4209` | Judged on both releases with agent-level STT, VAD, LLM, and TTS substituted. Declared HTTP responses let the app check memory-service health, create a session, send messages, and request a commit. | Generated a session wrapper for `Dev3Agent` with its own STT. Both tests passed. |
| T3 · kirklandsig/AIReceptionist · `9ad68a0ab2` | The bundled dental config reached the OpenAI realtime conversation on both releases. Running `asyncio.to_thread` inline produced valid evidence and two model responses. | The default `Receptionist(config=None, lifecycle=None)` raised `'NoneType' object has no attribute 'hours'`. |
| T4 · ngoanpv/DeepInterview · `bd6d136fff` | Judged on both releases with LLM, STT, TTS, and VAD substituted. Declared HTTP routes served a synthetic interview context and received the app's result POST. | Generated directly from the worker's entrypoint. Both generated tests needed the application-specific startup HTTP routes to reach session start. |
| T5 · blackdwarftech/siphon · `6965cdd6e1` | The exported platform instance was refused with `entrypoint must be an async function or module:function reference; got Agent`. | `bench_agent:agent is not a class of agent (a subclass of livekit.agents.Agent)`. |
| T6 · nickvasilescu/os1-her · `a3a7bc4e6c` | Judged on both releases after the real prewarm hook and a declared profile GET. Earful substituted the LLM, Fish Audio STT and TTS, VAD, turn detector, and operator voice. The run broke L2 rule a and did not observe a model response. | The default `SamanthaAgent` constructor raised `'NoneType' object has no attribute 'work'`. |
| P1 · pipecat-ai/pipecat, 07-function-calling | Judged on both releases. The real `get_current_weather` tool ran. Earful substituted STT, LLM, TTS, Silero VAD, and the local smart turn analyzer. | Generated from `07-function-calling.py:run_bot`. The conversation passed on both releases. The timing search found an M1 failure. |
| P2 · pipecat-ai/pipecat-examples, simple-chatbot · `9a0b4b981762` | Judged on both releases with the app's STT, LLM, TTS, VAD, and turn analyzer substituted. | Generated from `bot-openai.py:run_bot`. The conversation passed on both releases. The timing search found an M1 failure. |
| P3 · pipecat-ai/pipecat-examples, word-wrangler · `9a0b4b981762` | Refused on both releases with `GeminiLiveLLMService is an unsupported speech-to-speech model; Earful supports OpenAIRealtimeLLMService for realtime pipelines`. | Generated from the entrypoint. Both tests reached the unsupported realtime model and were refused. |
| P4 · pipecat-ai/pipecat, Flows food_ordering | On both releases the YAML flow accepted `choose_pizza` and reached the size prompt. The 1.17.0 pipeline ran with scripted turn completion. | Generated from the entrypoint. The conversation passed on both releases. The timing search found an M1 failure. |
| P5 · dograh-hq/dograh · `b5e30bd65d75` | The source pins a fork based on 1.12.0. The version-gate probe for that pin reported `earful.pipecat supports pipecat-ai from 1.16 up to, and not including, 1.18, and 1.12.0 is installed. Install a supported release with: pip install "earful[pipecat]"`. | The fork was inspected and its entrypoint was outside the run. |
| P6 · C4rohan/Lampline · `0c16a533f2b5` | A wrapper called the real voice session with the bundled front-desk graph and virtual transport. The Pydantic datetime schema built successfully and the application produced a reply on both releases. | `vpengine.session:VoiceSession must be a LiveKit Agent subclass or a Pipecat bot function`. |
| P7 · Sallyn0225/eidolon-sc · `d139f2cf2890` | The exported call wrapper lacks the standard coroutine signature. Passing it directly raised `_LiveCall.__init__() missing 6 required positional arguments: 'engine', 'store', 'speech', 'keys', 'outcome', and 'emotions'` on both releases. | `eidolon.call:_LiveCall must be a LiveKit Agent subclass or a Pipecat bot function`. |
| P8 · COSS-India/VoicEra · `3dd429756d71` | The version-gate probe for the app's pinned 1.8.1 reported `earful.pipecat supports pipecat-ai from 1.16 up to, and not including, 1.18, and 1.8.1 is installed. Install a supported release with: pip install "earful[pipecat]"`. | Outside the supported range. |

## Recording and hand-written rules

`earful record` used a deterministic loopback HTTP server implementing streaming OpenAI Chat Completions. It returned the same replies and tool arguments as the hand-written rules. Each case used two relative `Turn` objects. O2, P1 and P2 sent three, four and three HTTP completion requests respectively. Every request had a distinct context, including tool results and opening greetings. The recorded policies used `RecordedModel(path, claims={}, fallback=ScriptedModel().otherwise(...))`. These tools return information or a confirmation message, so the cases declared no durable effect claims.

Policy line counts include the `ScriptedModel()` expression, one line per rule, and the default rule, or the single `RecordedModel` expression including its fallback. They exclude shared setup, dialogue data, and the local server. The provider-profile search scheduled up to 12 initial candidates per policy. The totals include additional boundary runs.

| Application | Policy lines, hand-written / recorded | Cassette entries | Evidence from both policies |
| --- | ---: | ---: | --- |
| O2 · LiveKit 1.9.1 | 5 / 1 | 3 | Same confirmation tool, replies, and baseline verdicts. All 20 evaluated candidates per policy passed. |
| P1 · Pipecat 1.17.0 | 5 / 1 | 4 | Same weather tool, replies, and baseline verdicts. Five of 28 candidates per policy broke L1 milestone 3. |
| P2 · Pipecat 1.17.0 | 1 / 1 | 3 | Same replies and baseline verdicts. Four of 23 evaluated candidates per policy broke L1 milestone 3. |

## Incident trials

The archived searches yielded 493 distinct LiveKit issues and 328 Pipecat issues. Each original list screened the 30 newest issues against the frozen scope. The new searches used the original 26 LiveKit and 11 Pipecat terms, the same date sort and 100-result cap per term, and the inclusive window 2026-01-24 through 2026-11-24. The merged queries returned 504 and 332 issues. The continuation started below LiveKit #8468 and Pipecat #6694, skipping LiveKit #3702 and #5509 and Pipecat #5823, #5960, #6383, #6505 and #5305.

An eligible incident describes a concrete conversational symptom in the Python voice pipeline that scripted speech, frames, model output, tool timing, or lifecycle actions can exercise. Selection excludes provider-specific protocols, transport and infrastructure, proposals, and behavior without a conversational symptom. The original LiveKit screen also excludes realtime incidents, which appear separately below. The screen includes #6626 because it reports existing behavior with a concrete wake-filter test. The request for advice concerns the fix.

A reproduction requires a valid failure on an affected release or at the incident's stated event order and timing, plus a passing nearby negative control. When comparing releases, the same check must pass on the repaired release. The trials use entrypoints, `ContextPolicy`, application-specific `expect` checks, and small provider, lifecycle, or all-fault searches where the baseline supports search.

### Original sample · 3 of 10 reproduced

| Incident | Result and control |
| --- | --- |
| [LiveKit #8753](https://github.com/livekit/agents/issues/8753) | **Symptom shown, cause unconfirmed.** A 128 ms noise burst paused output at a 550 ms VAD silence setting and did not pause it at 300 ms. Both releases substituted VAD. |
| [LiveKit #8614](https://github.com/livekit/agents/issues/8614) | **Reproduced.** A tool read the tag written by `on_user_turn_completed`. The same check saw `None` on 1.8.12 with preemption enabled and `v` on 1.8.13. Turning off preemption passed on both releases. |
| [LiveKit #8590](https://github.com/livekit/agents/issues/8590) | Dynamic and fixed agent endpointing configurations completed the same scripted conversation on both releases. The probe did not measure learned endpointing delays across a handoff. |
| [LiveKit #8477](https://github.com/livekit/agents/issues/8477) | **Reproduced.** A busy supervisor blocked the next reply on 1.6.6. The same check passed on 1.8.13. Allowing the specific “cannot update agent: the agent is already running” message kept the 1.8.13 run valid and preserved the `app.raised` event in the ledger. Free-supervisor controls passed on both releases. |
| [LiveKit #8469](https://github.com/livekit/agents/issues/8469) | **Reproduced.** With playout stalled, a forced interruption left the early listening transition absent on the reported 1.8.8 release. The same check saw the transition by 5.5 s on 1.8.13. Standard playout reached it at 0.5 s on both. |
| [Pipecat #6905](https://github.com/pipecat-ai/pipecat/issues/6905) | `LLMSummarizeContextFrame uses its own summary model, which Earful cannot script`. The corresponding conversation without external summarization passed. |
| [Pipecat #6841](https://github.com/pipecat-ai/pipecat/issues/6841) | The entrypoint probe used an interim transcript 20 ms after the final and a reconstructed mute strategy. First-audio checks passed both with and without the late frame. The earlier reduced factory case showed a failure near the mute edge with a different frame setup. |
| [Pipecat #6819](https://github.com/pipecat-ai/pipecat/issues/6819) | **Symptom shown, cause unconfirmed.** A TTS break-tag transform broke M1 rule 2 on both releases and the plain control passed. The tags stayed out of the recorded model context. |
| [Pipecat #6769](https://github.com/pipecat-ai/pipecat/issues/6769) | A scripted 300 ms voice reconnect delay and the no-delay control both produced a reply after barge-in. The provider's reconnect handler was outside the trial. |
| [Pipecat #6694](https://github.com/pipecat-ai/pipecat/issues/6694) | The reported 1.15.0 is outside the supported range. On 1.16.0 and 1.17.0, the callback and model context both contained the original symbols. |

### Fresh sample · 3 of 10 reproduced

| Incident | Result and control |
| --- | --- |
| [LiveKit #8362](https://github.com/livekit/agents/issues/8362) | **Symptom shown, cause unconfirmed.** The delayed lookup broke L1 milestone 3 on both releases. The quick lookup passed. The separate check for a listening transition before the tool reply did not fail. |
| [LiveKit #8307](https://github.com/livekit/agents/issues/8307) | The next task lacked the completing call in the parallel-call case and the single-call control. The check failed in both, so the parallel-call cause remains unconfirmed. |
| [LiveKit #8279](https://github.com/livekit/agents/issues/8279) | **Reproduced.** The tool marked `IGNORE_ON_ENTER` stayed hidden on the next user turn after an awaited consent task on 1.8.10. The same check saw the tool on 1.9.1 and on both releases when the agent entered without the task. |
| [LiveKit #8258](https://github.com/livekit/agents/issues/8258) | **Reproduced.** A simultaneous duplicate lookup produced cancellation advice naming an unavailable tool on 1.8.10. The same model-context check passed on 1.9.1 and when duplicate lookups were allowed on 1.8.10. |
| [LiveKit #8044](https://github.com/livekit/agents/issues/8044) | **Symptom shown, cause unconfirmed.** With Python assertions disabled, a follow-up reply failed on 1.8.8 and passed on 1.9.1. The shorter-interruption control also lost its reply on 1.8.8. The test did not isolate the reported `audio_output` exception. |
| [Pipecat #6628](https://github.com/pipecat-ai/pipecat/issues/6628) | **Reproduced.** The tool ran Pipecat's summarization-range selector over the reported ordered history. On both releases a running async result let the range advance through index 6. With a synchronous `IN_PROGRESS` placeholder the range stopped at index 1, before the running call. The tool-result check distinguished the two. |
| [Pipecat #6626](https://github.com/pipecat-ai/pipecat/issues/6626) | On both tested releases, the blank wake phrase and the nonmatching phrase both filtered the user's words. The automatic model request generated by a turn with no recognized text did not contain those words. The reported fail-open behavior was absent. |
| [Pipecat #6578](https://github.com/pipecat-ai/pipecat/issues/6578) | **Symptom shown, cause unconfirmed.** Interrupting the Flows `tts_say` pre-action left the first-node tool unavailable on both releases. Both runs timed out in teardown. In the delayed-input control, the tool registered and ran. |
| [Pipecat #6561](https://github.com/pipecat-ai/pipecat/issues/6561) | The actual text aggregator kept both numbered markers with their sentences on 1.16.0 and 1.17.0. The decimal control also kept its sentence intact. Both speech cases played audio. The reported development build was outside the run. |
| [Pipecat #6402](https://github.com/pipecat-ai/pipecat/issues/6402) | **Symptom shown, cause unconfirmed.** Using the three-word turn-start strategy for the Chinese utterance broke L2 rule a on both releases. The English utterance using the default strategy passed. The check still witnessed an interruption, so the trial did not isolate the word-counting mechanism. |

### Speech-to-speech

The interrupted booking from [LiveKit #6569](https://github.com/livekit/agents/issues/6569) broke A2 and M2 rule d on LiveKit 1.5.6. The same case passed on 1.9.1, and the single-turn control passed on both. The equivalent Pipecat interruption and its control passed on both supported releases. [LiveKit #8489](https://github.com/livekit/agents/issues/8489) and [LiveKit #8272](https://github.com/livekit/agents/issues/8272) were screened as realtime reports. These cases did not attempt those two triggers.

### Issues screened out

These are the exclusions encountered through the fifth eligible issue in each queue, in addition to the explicit historical exclusions in the method.

| Queue | Reason | Issue numbers |
| --- | --- | --- |
| Original LiveKit | Provider, realtime, or model behavior | 8737, 8704, 8702, 8662, 8637, 8636, 8622, 8596, 8585, 8567, 8512, 8489 |
| Original LiveKit | Room, process, or resource management | 8606, 8496 |
| Original LiveKit | Feature request, question, or no modeled conversational symptom | 8723, 8679, 8611, 8595, 8578, 8574, 8536, 8535, 8523, 8514, 8503 |
| Original Pipecat | Provider, realtime, or model behavior | 6901, 6897, 6896, 6887, 6884, 6849, 6770, 6743 |
| Original Pipecat | Transport, process, or resource management | 6985, 6959, 6874, 6872, 6827, 6806 |
| Original Pipecat | Feature request, question, or no modeled conversational symptom | 6956, 6955, 6928, 6868, 6864, 6823, 6787, 6768, 6744, 6732, 6698 |
| Fresh LiveKit | Provider protocol, realtime model, or duplex-only trigger | 8461, 8441, 8438, 8427, 8426, 8405, 8388, 8317, 8315, 8311, 8309, 8302, 8272, 8260, 8248, 8227, 8217, 8189, 8077, 8076 |
| Fresh LiveKit | Room, process, infrastructure, or resource management | 8406, 8367, 8348, 8288, 8241, 8225, 8223, 8221, 8092 |
| Fresh LiveKit | Feature request or documentation | 8466, 8460, 8366, 8340, 8284, 8129, 8124, 8118 |
| Fresh Pipecat | Provider protocol or realtime model behavior | 6565, 6539, 6514, 6513, 6491, 6487, 6482, 6479, 6477, 6412, 6404 |
| Fresh Pipecat | Transport, infrastructure, or test tooling | 6613, 6563, 6495, 6493, 6440, 6414 |
| Fresh Pipecat | Feature request or no modeled conversational symptom | 6686, 6635, 6634, 6511, 6471 |
