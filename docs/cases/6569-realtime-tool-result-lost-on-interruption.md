# livekit/agents#6569 and an interrupted realtime tool result

[Live timeline](https://smartfox96.github.io/earful/livekit-6569.html)

The upstream report describes a Gemini Live session whose tool response could be lost
when audio and a tool call were generated in the same turn. Earful exercises the
lost-result behavior with an in-memory realtime model and a reservation app. In this
conversation, missing context leads to a duplicate booking. [Upstream issue](https://github.com/livekit/agents/issues/6569)

Bundle: `tests/bundles/lk-1.5.6.realtime_book_then_interrupt.A2-rule/`

Recorded ledger hash on 1.5.6:
`db0801839d34f31c1665b4b4bdecd459389e50cd220f360b527d0646c0d9e04e`

## The conversation

The caller asks for a table for six from 0.5 to 2.5 seconds. The model starts
speaking its acknowledgment and calls `create_reservation` in the same response.
The backend commits the booking. From 5.0 to 6.0 seconds, the caller interrupts to
ask whether the table is by the window. The policy reissues the booking if its
context lacks the tool result. The case authorizes one reservation.

## Verdicts

| Adapter and releases | M2 | A2 | Durable bookings | Realtime truncations |
| --- | --- | --- | --- | --- |
| LiveKit 1.5.6, 1.5.7, 1.6.5, 1.6.6 | Fail on rule d | Fail | 2 | 1 |
| LiveKit 1.8.12, 1.8.13, 1.9.0, 1.9.1, 1.9.2 | Pass | Pass | 1 | 1 |
| Pipecat 1.16.0, 1.17.0, 1.18.0 | Pass | Pass | 1 | 1 |

On affected LiveKit releases, the next model context preserves the completed
tool's call item and omits its result. M2 rule d sees “1 call item(s) and 0 result
item(s)” for the completed call. The write commits twice, so A2 fails. LiveKit
1.6.6 already passes the cascaded booking case for #3702, where an interruption
lost both the call and its result. The realtime case first passes on the tested
1.8.12 release. [Cascaded case](3702-tool-result-lost-on-interruption.md)

The Pipecat case runs the same two user speeches and booking policy with
`OpenAIRealtimeLLMService`. It passes A2, A3, M1, M2, L1 and L2. The single-speech
control finishes one booking and answers on every tested release of both adapters.

## Reproduce

```sh
.venvs/lk-1.5.6/bin/earful replay tests/bundles/lk-1.5.6.realtime_book_then_interrupt.A2-rule --expect reproduced
.venvs/lk-1.8.12/bin/earful replay tests/bundles/lk-1.5.6.realtime_book_then_interrupt.A2-rule --expect clean
.venvs/pc-1.17.0/bin/earful run earful.pipecat.cases:realtime_book_then_interrupt --require A2 --require M2
```

Use `scripts/spike_6569.py` to compare twenty repeated LiveKit runs and the
uninterrupted control on an installed release.
