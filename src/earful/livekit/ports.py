"""Bind an AgentSession to the run kernel."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import livekit.agents as lk

from ..core import backend as backends
from ..core.search import CaseRefused
from ..scripted.case import check_intent_tools
from ..scripted.ceilings import cancel
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.activity import Observed
from . import options, seams, tools
from .case import Case
from .config import (
    _declared_session,
    _effective_session,
    _header,
    _session_kwargs,
    _switches,
    watch_session_options,
)
from .container import VirtualJobContext
from .entrypoint import start_entrypoint
from .memory import Handles, watch_agent, watch_session_events
from .providers import (
    ScriptedLLM,
    StampedTTS,
    record_errors_in,
    starting_history,
    stop_recording_errors,
)
from .scaffold import scaffold
from .seams import TranscriptSynchronizer, io
from .user import Microphone, ScriptedSTT, ScriptedVAD
from .witness import _tap, _WarningCollector


class _NullTextOutput(io.TextOutput):
    def __init__(self) -> None:
        super().__init__(label="EarfulNullText", next_in_chain=None)

    async def capture_text(self, text: str) -> None:
        pass

    def flush(self) -> None:
        pass


@asynccontextmanager
async def build(case: Case, context: RunContext) -> AsyncIterator[RunPorts]:
    ledger, harness_errors, backend = context.ledger, context.errors, context.backend
    witness = tools.ToolWitness(ledger, case.effects)
    warnings = _WarningCollector(logging.getLogger("livekit.agents"))
    warnings.open()
    witness_token = tools.install(witness)
    backend_token = backends.install(backend)
    errors_token = record_errors_in(harness_errors)
    try:
        async with AsyncExitStack() as stack:
            if case.entrypoint is not None:
                yield await start_entrypoint(case, context, witness, stack)
            else:
                yield await _session(case, context, witness, stack)
    finally:
        warnings.close()
        stop_recording_errors(errors_token)
        backends.uninstall(backend_token)
        tools.uninstall(witness_token)
    if witness.refusal is not None:
        raise ValueError(witness.refusal)
    context.warnings = warnings.messages


async def _session(
    case: Case, context: RunContext, witness: tools.ToolWitness, stack: AsyncExitStack
) -> RunPorts:
    assert case.agent is not None
    if case.scripted_turns is not True:
        raise CaseRefused(
            "Earful builds its own LiveKit session and cannot verify the application's "
            "turn detector. Pass Case(entrypoint=...) to run the application's entrypoint, "
            "or Case(scripted_turns=True) for silence-based turn detection."
        )
    ledger, harness_errors = context.ledger, context.errors
    declared_us, declared_faults = context.declared_us, context.declared_faults
    world_origin = context.origin

    def _int_faults(of: str) -> dict[int, int]:
        return {k: v for k, v in declared_faults(of).items() if v is not None}

    vctx = VirtualJobContext(
        room_name=case.room_name,
        job_metadata=case.job_metadata,
        participant_identity=case.participant_identity,
        participant_attributes=case.participant_attributes,
        ledger=ledger,
    )
    stack.enter_context(seams.bind_job_context(vctx))
    stt = ScriptedSTT(
        ledger,
        case.speeches,
        world_origin,
        trailing_interim=_int_faults("stt.trailing_interim"),
        revise=_int_faults("stt.revise"),
    )
    handles = Handles()
    model = ScriptedLLM(
        ledger,
        case.policy,
        harness_errors,
        ttft_us=declared_us("llm.ttft"),
        duration_us=declared_us("llm.duration"),
        handles=handles,
        delivered=stt.delivered,
    )
    tts = StampedTTS(
        ledger,
        model.replies,
        handles=handles,
        seconds_per_letter=case.seconds_per_letter,
        ttfb=case.tts_ttfb,
        ttfb_us=declared_us("tts.ttfb"),
        drop_word_events=declared_faults("tts.drop_word_events"),
        reconnect_delay=_int_faults("tts.reconnect_delay"),
    )
    session = lk.AgentSession(
        vad=ScriptedVAD(
            ledger,
            case.speeches,
            world_origin,
            min_speech_duration=case.vad_min_speech,
            min_silence_duration=case.vad_min_silence,
            early_eou=_int_faults("turn.early_eou"),
            late_eou=_int_faults("turn.late_eou"),
        ),
        stt=stt,
        llm=model,
        tts=tts,
        **_session_kwargs(case),
    )

    microphone = Microphone(case.speeches, world_origin)
    sink = case.sink(ledger, tts.table, can_pause=case.sink_can_pause)
    sync = TranscriptSynchronizer(next_in_chain_audio=sink, next_in_chain_text=_NullTextOutput())
    session.input.audio = microphone
    session.output.audio = sync.audio_output
    session.output.transcription = sync.text_output

    # The agent is built first, so that the header can name its tools and state its options.
    agent = case.agent()
    refusal = options.agent_refusal(agent, session)
    if refusal is not None:
        raise CaseRefused(refusal)
    found = {**tools.witness_session_tools(session), **await tools.witness_agent_tools(agent)}

    def _on_next_agent(next_agent: lk.Agent) -> None:
        tools.witness_agent_tools_sync(next_agent)
        watch_agent(next_agent, context.raised, handles)

    seams.watch_activity_updates(session, _on_next_agent)
    scenario = _header(case, found, starting_history(agent.chat_ctx.items))

    declared = {**_declared_session(case), **_switches(case)}
    effective = _effective_session(session)
    for name, value in declared.items():
        if value != effective[name]:
            harness_errors.append(
                f"declared {name} = {value}, but the session holds {effective[name]}"
            )

    checked = [agent]
    closed: asyncio.Future[Ended] = asyncio.get_running_loop().create_future()

    def on_close(event: Any) -> None:
        microphone.close()
        if not closed.done():
            closed.set_result(Ended(ledger.now_us(), seams.close_reason(event.reason)))

    context.raised.tool_errors = witness.exceptions
    context.raised.control = (lk.StopResponse,)

    async def start() -> asyncio.Future[Ended]:
        _tap(
            session,
            ledger,
            harness_errors,
            checked=checked,
            handles=handles,
            memory=model.memory,
            raised=context.raised,
        )
        session.on("close", on_close)
        watch_session_events(session, context.raised)
        watch_session_options(session, ledger, witness)
        watch_agent(agent, context.raised, handles)
        prev_update = session.update_agent

        def _watch_handoff(next_agent: lk.Agent) -> None:
            watch_agent(next_agent, context.raised, handles)
            prev_update(next_agent)

        setattr(session, "update_agent", _watch_handoff)  # noqa: B010 - instance wrapper
        model.memory.seed(list(agent.chat_ctx.items))
        await session.start(agent)
        stt.begin()
        microphone.open()
        return closed

    async def drain() -> None:
        session.shutdown(drain=True)

    async def close_session(after: str) -> None:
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

    async def disconnect() -> None:
        microphone.close()
        await close_session(" of the hangup")

    def history() -> FinalHistory:
        return {
            "read_from": "AgentSession.history",
            "items": model.memory.items(list(session.history.items)),
        }

    async def close() -> None:
        microphone.close()
        stt.end()
        if not closed.done():
            await close_session("")
        await sync.aclose()
        if not harness_errors:
            available = set(found)
            for active in checked:
                available.update(tools.tool_names(active.tools))
            check_intent_tools(case.intents, available | case.effects.keys())

        context.stamp_errors, context.underruns = sink.stamp_errors, sink.underruns
        if model.refusal is not None and witness.refusal is None:
            witness.refusal = model.refusal

    return RunPorts(
        config=lambda: scenario,
        start=start,
        input=stt.script,
        parties={
            "the scripted user is still to speak": stt.script,
            "the model is answering": model.activity,
            "the voice is synthesizing": tts.activity,
            "the session is thinking or speaking": Observed(
                lambda: session.agent_state in ("thinking", "speaking")
            ),
        },
        running=witness.running,
        drain=drain,
        disconnect=disconnect,
        history=history,
        close=close,
    )


__all__ = ["build", "scaffold"]
