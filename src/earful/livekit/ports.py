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
from ..scripted.kernel.ports import Ended, RunPorts
from ..scripted.kernel.run import RunContext
from . import options, seams, tools
from .case import Case
from .config import (
    _declared_session,
    _effective_session,
    _header,
    _session_kwargs,
    _switches,
    make_agent_options_handler,
    watch_session_options,
)
from .container import VirtualEnv, VirtualJobContext
from .entrypoint import start_entrypoint
from .memory import watch_agent, watch_session_events
from .providers import (
    record_errors_in,
    starting_history,
    stop_recording_errors,
)
from .scaffold import scaffold
from .voice import watch_session_say
from .wiring import build_kit, session_ports
from .witness import _tap, _WarningCollector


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
            await stack.enter_async_context(seams.bind_http_context())
            stack.enter_context(seams.patch_builtin_cancellable_tools(tools.witness_tool))
            stack.enter_context(seams.patch_background_audio())
            stack.enter_context(seams.stub_silero_vad())
            stack.enter_context(seams.skip_turn_detector_languages())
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
        raise CaseRefused(witness.refusal)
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
    closed: asyncio.Future[Ended] = asyncio.get_running_loop().create_future()

    def end(reason: str) -> None:
        kit.microphone.close()
        if not closed.done():
            closed.set_result(Ended(ledger.now_us(), reason))

    vctx = VirtualJobContext(
        room_name=case.room_name,
        room_metadata=case.room_metadata,
        job_metadata=case.job_metadata,
        participant_identity=case.participant_identity,
        participant_metadata=case.participant_metadata,
        participant_attributes=case.participant_attributes,
        participant_kind=case.participant_kind,
        ledger=ledger,
        on_close=end,
    )
    stack.enter_context(VirtualEnv())
    stack.enter_context(seams.bind_job_context(vctx))
    kit = build_kit(case, context, stack)
    session = lk.AgentSession(
        vad=kit.vad,
        stt=kit.stt,
        llm=kit.model,
        tts=kit.tts,
        **_session_kwargs(case),
    )
    session.input.audio = kit.microphone
    session.output.audio = kit.sync.audio_output
    session.output.transcription = kit.sync.text_output

    # The agent is built first, so that the header can name its tools and state its options.
    agent = case.agent()
    refusal = options.agent_refusal(agent, session)
    if refusal is not None:
        raise CaseRefused(refusal)
    found = {**tools.witness_session_tools(session), **await tools.witness_agent_tools(agent)}
    agent_options_handler = make_agent_options_handler(ledger, witness, entrypoint=False)

    checked = [agent]

    def _on_next_agent(next_agent: lk.Agent) -> None:
        next_refusal = options.agent_refusal(next_agent, session)
        if next_refusal is not None:
            if any(f"sets its own {opt}" in next_refusal for opt in options.AGENT_REFUSED):
                if witness.refusal is None:
                    witness.refusal = next_refusal
                raise CaseRefused(next_refusal)
            if not any(next_agent is seen for seen in checked):
                checked.append(next_agent)
                harness_errors.append(f"an agent that became active during the run: {next_refusal}")
        tools.witness_agent_tools_sync(next_agent)
        watch_agent(
            next_agent, context.raised, kit.handles, on_update_options=agent_options_handler
        )

    seams.watch_activity_updates(session, _on_next_agent)
    scenario = _header(case, found, starting_history(agent.chat_ctx.items))

    declared = {**_declared_session(case), **_switches(case)}
    effective = _effective_session(session)
    for name, value in declared.items():
        if value != effective[name]:
            harness_errors.append(
                f"declared {name} = {value}, but the session holds {effective[name]}"
            )

    def on_close(event: Any) -> None:
        end(seams.close_reason(event.reason))

    context.raised.tool_errors = witness.exceptions
    context.raised.control = (lk.StopResponse,)

    async def on_start() -> None:
        _tap(
            session,
            ledger,
            harness_errors,
            checked=checked,
            handles=kit.handles,
            memory=kit.model.memory,
            raised=context.raised,
        )
        session.on("close", on_close)
        watch_session_events(session, context.raised)
        watch_session_options(session, ledger, witness)
        watch_session_say(session, kit.tts, kit.handles)
        watch_agent(agent, context.raised, kit.handles, on_update_options=agent_options_handler)

        def _make_handoff(prev_update: Any) -> Any:
            def _watch_handoff(next_agent: lk.Agent) -> None:
                watch_agent(
                    next_agent,
                    context.raised,
                    kit.handles,
                    on_update_options=agent_options_handler,
                )
                prev_update(next_agent)

            return _watch_handoff

        seams.wrap_session_update_agent(session, _make_handoff)
        kit.model.memory.seed(list(agent.chat_ctx.items))
        vctx.room.set_connected(True)
        vctx.attach_session(session)
        await session.start(agent)

    async def check_tools_after_close() -> None:
        await vctx.run_shutdown_callbacks(on_error=context.raised.capture)
        if not harness_errors:
            available = set(found)
            for active in checked:
                available.update(tools.tool_names(active.tools))
            check_intent_tools(case, available | case.effects.keys())

    return session_ports(
        case=case,
        context=context,
        kit=kit,
        session=session,
        witness=witness,
        scenario=scenario,
        closed=closed,
        on_start=on_start,
        after_close_session=check_tools_after_close,
        on_disconnect=lambda: vctx.room.disconnect_remote(case.participant_identity),
    )


__all__ = ["build", "scaffold"]
