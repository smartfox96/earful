"""Shared party assembly and ``RunPorts`` wiring for LiveKit ``agent=`` and ``entrypoint=`` runs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import livekit.agents as lk

from ..scripted.ceilings import cancel
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.activity import Observed
from ..scripted.parties.faults import FaultPlan
from ..scripted.parties.realtime import ScriptedRealtimeServer
from . import seams, tools
from .case import Case
from .memory import Handles, Memory
from .providers import ScriptedLLM, StampedTTS
from .seams import TranscriptSynchronizer, io
from .user import Microphone, ScriptedSTT, ScriptedVAD


class NullTextOutput(io.TextOutput):
    def __init__(self) -> None:
        super().__init__(label="EarfulNullText", next_in_chain=None)

    async def capture_text(self, text: str) -> None:
        pass

    def flush(self) -> None:
        pass


@dataclass
class SessionKit:
    """The scripted parties and audio endpoints constructed once for a LiveKit run."""

    faults: FaultPlan
    vad: ScriptedVAD
    stt: ScriptedSTT
    handles: Handles
    model: ScriptedLLM
    tts: StampedTTS
    microphone: Microphone
    sink: Any
    sync: TranscriptSynchronizer


def build_kit(case: Case, context: RunContext) -> SessionKit:
    """Construct the run's scripted VAD, STT, LLM, TTS, microphone, and output sink."""
    faults = FaultPlan.from_run(context)
    ledger, harness_errors, world_origin = context.ledger, context.errors, context.origin
    vad = ScriptedVAD(
        ledger,
        case.speeches,
        world_origin,
        min_speech_duration=case.vad_min_speech,
        min_silence_duration=case.vad_min_silence,
        early_eou=faults.early_eou,
        late_eou=faults.late_eou,
    )
    stt = ScriptedSTT(
        ledger,
        case.speeches,
        world_origin,
        trailing_interim=faults.trailing_interim,
        revise=faults.revise,
    )
    handles = Handles()
    model = ScriptedLLM(
        ledger,
        case.policy,
        harness_errors,
        ttft_us=faults.ttft_us,
        duration_us=faults.duration_us,
        faults=faults,
        handles=handles,
        delivered=stt.delivered,
    )
    tts = StampedTTS(
        ledger,
        model.replies,
        handles=handles,
        seconds_per_letter=case.seconds_per_letter,
        ttfb=case.tts_ttfb,
        ttfb_us=faults.ttfb_us,
        synthesis_rate=case.tts_synthesis_rate,
        drop_word_events=faults.drop_word_events,
        burst=faults.tts_burst,
        stall=faults.tts_stall,
        reconnect_delay=faults.reconnect_delay,
    )
    microphone = Microphone(case.speeches, world_origin)
    sink = case.sink(ledger, tts.table, can_pause=case.sink_can_pause)
    finalizer = seams.field(sink, "set_supplied_finalizer")
    if callable(finalizer):
        finalizer(tts.finalize_supplied)
    sync = TranscriptSynchronizer(next_in_chain_audio=sink, next_in_chain_text=NullTextOutput())
    return SessionKit(faults, vad, stt, handles, model, tts, microphone, sink, sync)


async def close_session(
    session: lk.AgentSession[Any],
    case: Case,
    witness: tools.ToolWitness,
    harness_errors: list[str],
    after: str,
) -> None:
    """Close ``session`` within ``case.drain_timeout``, cancelling stuck tools if needed."""
    closing = asyncio.ensure_future(session.aclose())
    done, _ = await asyncio.wait({closing}, timeout=case.drain_timeout)
    if not done:
        # Some releases cannot close a session while one of its tools is stuck.
        stuck = await witness.cancel_running(case.drain_timeout)
        if stuck and not harness_errors:
            harness_errors.append(f"tool {', '.join(stuck)} did not stop when cancelled")
        done, _ = await asyncio.wait({closing}, timeout=case.drain_timeout)
    if done:
        closing.result()
    else:
        cancel(closing)
        if not harness_errors:
            harness_errors.append(
                f"the session did not close within {case.drain_timeout:g} s{after}"
            )


def session_ports(
    *,
    case: Case,
    context: RunContext,
    kit: SessionKit,
    session: lk.AgentSession[Any],
    witness: tools.ToolWitness,
    scenario: dict[str, Any],
    closed: asyncio.Future[Ended],
    on_start: Callable[[], Awaitable[None]],
    after_close_session: Callable[[], Awaitable[None]] | None = None,
    rt_server: ScriptedRealtimeServer | None = None,
    memory: Memory | None = None,
    sink: Any | None = None,
    sync: TranscriptSynchronizer | None = None,
) -> RunPorts:
    """Assemble ``RunPorts`` for an ``AgentSession`` (cascade or realtime, direct or entrypoint)."""
    active_memory = memory if memory is not None else kit.model.memory
    active_sink = sink if sink is not None else kit.sink
    active_sync = sync if sync is not None else kit.sync

    async def start() -> asyncio.Future[Ended]:
        await on_start()
        if rt_server is None:
            kit.stt.begin()
        kit.microphone.open()
        return closed

    async def drain() -> None:
        session.shutdown(drain=True)

    async def disconnect() -> None:
        kit.microphone.close()
        await close_session(session, case, witness, context.errors, " of the hangup")

    def history() -> FinalHistory:
        return {
            "read_from": "AgentSession.history",
            "items": active_memory.items(list(session.history.items)),
        }

    async def close() -> None:
        kit.microphone.close()
        kit.stt.end()
        if not closed.done():
            await close_session(session, case, witness, context.errors, "")
        if after_close_session is not None:
            await after_close_session()
        await active_sync.aclose()
        if active_sync is not kit.sync:
            await kit.sync.aclose()
        context.stamp_errors, context.underruns = active_sink.stamp_errors, active_sink.underruns
        if kit.model.refusal is not None and witness.refusal is None:
            witness.refusal = kit.model.refusal

    if rt_server is not None:
        input_sched: Any = rt_server.schedule
        parties: dict[str, Any] = {
            "the scripted user is still to speak": rt_server.schedule,
            "the realtime model is answering": rt_server.activity,
            "the session is thinking or speaking": Observed(
                lambda: session.agent_state in ("thinking", "speaking")
            ),
        }
    else:
        input_sched = kit.stt.script
        parties = {
            "the scripted user is still to speak": kit.stt.script,
            "the model is answering": kit.model.activity,
            "the voice is synthesizing": kit.tts.activity,
            "the session is thinking or speaking": Observed(
                lambda: session.agent_state in ("thinking", "speaking")
            ),
        }

    return RunPorts(
        config=lambda: scenario,
        start=start,
        input=input_sched,
        parties=parties,
        running=witness.running,
        drain=drain,
        disconnect=disconnect,
        history=history,
        close=close,
    )


__all__ = ["NullTextOutput", "SessionKit", "build_kit", "close_session", "session_ports"]
