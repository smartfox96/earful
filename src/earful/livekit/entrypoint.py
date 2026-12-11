"""Run an unmodified LiveKit ``entrypoint(ctx)`` inside ``VirtualJobContext`` with
single-seam ``AgentSession`` and ``Agent`` provider/turn-detector interception."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from typing import Any

import livekit.agents as lk
from livekit.agents.utils import is_given

from ..core.backend import Effect
from ..core.search import CaseRefused
from ..core.semantic_vad import parse_turn_detection
from ..core.timebase import to_us
from ..scripted import patches
from ..scripted.case import check_intent_tools
from ..scripted.ceilings import cancel
from ..scripted.entrypoint import await_ready, call_guarded, resolve_entrypoint
from ..scripted.kernel.ports import Ended, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.realtime import ScriptedRealtimeServer
from . import options, seams, tools
from .case import Case
from .config import _header, make_agent_options_handler, watch_session_options
from .container import VirtualEnv, VirtualJobContext
from .memory import Memory, watch_agent, watch_session_events
from .providers import starting_history
from .realtime import ScriptedRealtimeModel
from .seams import TranscriptSynchronizer
from .substitution import (
    ScriptedTurnDetector,
    describe_provider,
    realtime_turn_handling,
    substitute_agent_providers,
    substitute_session_kwargs,
)
from .voice import StampedTTS, watch_session_say
from .wiring import NullTextOutput, build_kit, register_sync, session_ports
from .witness import _tap

_ROOM_START_KWARGS = (
    "room",
    "room_options",
    "room_input_options",
    "room_output_options",
    "record",
)


def _route(session: Any, microphone: Any, sync: TranscriptSynchronizer) -> None:
    """For the run, the application's session hears Earful's microphone and speaks into
    Earful's sink and transcript, as a room would give it."""
    if microphone is not None:
        patches.setattr(session.input, "audio", microphone)
    patches.setattr(session.output, "audio", sync.audio_output)
    patches.setattr(session.output, "transcription", sync.text_output)


async def start_entrypoint(
    case: Case,
    context: RunContext,
    witness: tools.ToolWitness,
    stack: AsyncExitStack,
) -> RunPorts:
    """Launch ``case.entrypoint`` inside ``VirtualEnv`` + ``VirtualJobContext`` up to
    ``AgentSession.start()``, then return ``RunPorts`` ready for ``run.start`` and driving."""
    assert case.entrypoint is not None
    raw_entry: Any = (
        resolve_entrypoint(case.entrypoint) if isinstance(case.entrypoint, str) else case.entrypoint
    )
    server_prewarm: Any = None
    if seams.is_server_or_options(raw_entry):
        entry_fn, server_prewarm = seams.unwrap_entrypoint_target(raw_entry)
    else:
        entry_fn = raw_entry
    kit = build_kit(case, context, stack)
    turn_detector = ScriptedTurnDetector(ledger=context.ledger, late_eou=kit.faults.late_eou)

    substituted: dict[str, str] = {}
    found_tools: dict[str, Effect | None] = {}
    checked: list[lk.Agent] = []
    captured: dict[str, Any] = {}
    return await _start_entrypoint_body(
        case=case,
        context=context,
        witness=witness,
        stack=stack,
        entry_fn=entry_fn,
        server_prewarm=server_prewarm,
        kit=kit,
        turn_detector=turn_detector,
        substituted=substituted,
        found_tools=found_tools,
        checked=checked,
        captured=captured,
    )


async def _start_entrypoint_body(
    *,
    case: Case,
    context: RunContext,
    witness: tools.ToolWitness,
    stack: AsyncExitStack,
    entry_fn: Any,
    server_prewarm: Any,
    kit: Any,
    turn_detector: ScriptedTurnDetector,
    substituted: dict[str, str],
    found_tools: dict[str, Effect | None],
    checked: list[lk.Agent],
    captured: dict[str, Any],
) -> RunPorts:
    ledger, harness_errors, world_origin = context.ledger, context.errors, context.origin
    closed: asyncio.Future[Ended] = asyncio.get_running_loop().create_future()
    ready = asyncio.Event()
    proceed = asyncio.Event()
    started_done = asyncio.Event()

    def _finish_closed(reason: str) -> None:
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
        on_close=_finish_closed,
    )
    agent_options_handler = make_agent_options_handler(
        ledger,
        witness,
        entrypoint=True,
        substituted=substituted,
        is_realtime=lambda: bool(captured.get("is_realtime")),
    )

    def _prepare_agent(agent: lk.Agent) -> None:
        if any(agent is seen for seen in checked):
            return
        checked.append(agent)
        session = captured.get("session")
        if session is not None:
            refusal = options.agent_refusal(agent, session, entrypoint=True)
            if refusal is not None:
                if witness.refusal is None:
                    witness.refusal = refusal
                raise CaseRefused(refusal)
        try:
            cand = seams.agent_option(agent, "llm")
        except ValueError:
            cand = seams.NOT_GIVEN
        if is_given(cand) and cand is not None:
            sess_rt = bool(captured.get("is_realtime"))
            if seams.is_realtime_model(cand) != sess_rt:
                msg = (
                    f"handoff to {type(agent).__name__} switches between cascade and realtime "
                    "modes mid-run, which Earful does not model"
                )
                if witness.refusal is None:
                    witness.refusal = msg
                raise CaseRefused(msg)
        substitute_agent_providers(
            agent, substituted, turn_detector, allow_realtime=bool(captured.get("is_realtime"))
        )
        found_tools.update(tools.witness_agent_tools_sync(agent))
        watch_agent(agent, context.raised, kit.handles, on_update_options=agent_options_handler)

    def _install_realtime(
        raw_provider: Any = None,
    ) -> tuple[ScriptedRealtimeModel, TranscriptSynchronizer]:
        td_spec = parse_turn_detection(seams.realtime_turn_detection(raw_provider))
        if td_spec is not None and td_spec.mode == "semantic_vad":
            captured["realtime_turn_detection"] = td_spec.to_json()
        rt_server = ScriptedRealtimeServer(
            ledger,
            case.policy,
            harness_errors,
            case.timed_speeches,
            world_origin,
            faults=kit.faults,
            seconds_per_letter=case.seconds_per_letter,
            tts_ttfb=case.tts_ttfb,
            tts_synthesis_rate=case.tts_synthesis_rate,
            vad_min_speech_us=to_us(case.vad_min_speech),
            vad_min_silence_us=to_us(case.vad_min_silence),
            turn_detection=td_spec,
        )
        rt_memory = Memory(rt_server.replies, kit.handles, rt_server.delivered)
        rt_model = ScriptedRealtimeModel(
            rt_server,
            world_origin,
            rt_memory,
            kit.handles,
            turn_detection=td_spec is None or td_spec.mode != "disabled",
        )
        rt_tts = StampedTTS(
            ledger,
            rt_server.replies,
            handles=kit.handles,
            seconds_per_letter=case.seconds_per_letter,
            ttfb=case.tts_ttfb,
            table=rt_server.table,
            next_utterance=rt_server.next_utterance,
        )
        rt_sink = case.sink(ledger, rt_server.table, can_pause=case.sink_can_pause)
        seams.set_supplied_finalizer(rt_sink, rt_tts.finalize_supplied)
        rt_sync = seams.make_synchronizer(
            rt_sink, NullTextOutput(), seconds_per_letter=case.seconds_per_letter
        )
        captured["rt_server"] = rt_server
        captured["rt_memory"] = rt_memory
        captured["rt_tts"] = rt_tts
        captured["rt_sink"] = rt_sink
        captured["close_rt_sync"] = register_sync(stack, rt_sync)
        return rt_model, rt_sync

    def _on_init(session: Any, orig_init: Any, *args: Any, **kwargs: Any) -> None:
        if "session" in captured:
            raise CaseRefused(
                "entrypoint created more than one AgentSession; "
                "Earful models a single session per run"
            )
        options.refuse_entrypoint_session_kwargs(kwargs)
        raw_llm = kwargs.get("llm", seams.NOT_GIVEN)
        is_realtime = is_given(raw_llm) and raw_llm is not None and seams.is_realtime_model(raw_llm)
        if is_realtime:
            substituted["realtime_model"] = describe_provider(raw_llm)
            for opt in ("stt", "tts", "vad"):
                if opt in kwargs and is_given(kwargs[opt]) and kwargs[opt] is not None:
                    substituted[opt] = describe_provider(kwargs[opt])
            rt_model, rt_sync = _install_realtime(raw_llm)
            kwargs["turn_handling"] = realtime_turn_handling(case, kwargs, substituted)
            kwargs["vad"] = None
            kwargs["stt"] = None
            kwargs["llm"] = rt_model
            kwargs["tts"] = captured["rt_tts"] if "tts" in substituted else None
            kwargs["aec_warmup_duration"] = None
            orig_init(session, *args, **kwargs)
            _route(session, kit.microphone, rt_sync)
            watch_session_events(session, context.raised)
            captured["session"] = session
            return

        substitute_session_kwargs(case, kwargs, substituted, turn_detector)
        kwargs["vad"] = kit.vad
        kwargs["stt"] = kit.stt
        kwargs["llm"] = kit.model
        kwargs["tts"] = kit.tts
        kwargs["aec_warmup_duration"] = None
        orig_init(session, *args, **kwargs)
        _route(session, kit.microphone, kit.sync)
        watch_session_events(session, context.raised)
        captured["session"] = session

    async def _on_start(
        session: Any, orig_start: Any, agent: lk.Agent, *args: Any, **kwargs: Any
    ) -> Any:
        captured["session"] = session
        captured["agent"] = agent
        vctx.room.set_connected(True)
        vctx.attach_session(session)
        refusal = options.agent_refusal(agent, session, entrypoint=True)
        if refusal is not None:
            raise CaseRefused(refusal)
        raw_agent_llm: Any = None
        try:
            cand = seams.agent_option(agent, "llm")
            if is_given(cand) and cand is not None and seams.is_realtime_model(cand):
                raw_agent_llm = cand
        except ValueError:
            pass
        saw_realtime = substitute_agent_providers(agent, substituted, turn_detector)
        if captured.get("rt_server") is None and saw_realtime:
            rt_model, rt_sync = _install_realtime(raw_agent_llm)
            interruption = {**session.options.interruption, "mode": "vad"}
            seams.upgrade_session_to_realtime(session, rt_model, interruption)
            _route(session, None, rt_sync)
        captured["is_realtime"] = captured.get("rt_server") is not None
        if any(k == "turn_detection" or k.endswith(".turn_detection") for k in substituted):
            kit.vad.clear_late_eou()
        checked.append(agent)
        found_tools.update(tools.witness_session_tools(session))
        found_tools.update(await tools.witness_agent_tools(agent))
        seams.watch_activity_updates(session, _prepare_agent)
        ready.set()
        await proceed.wait()
        active_memory: Memory = captured.get("rt_memory", kit.model.memory)
        _tap(
            session,
            ledger,
            harness_errors,
            checked=checked,
            handles=kit.handles,
            memory=active_memory,
            raised=context.raised,
            allow_provider_substitution=True,
            substituted=substituted,
            turn_detector=turn_detector,
        )
        session.on("close", lambda ev: _finish_closed(seams.close_reason(ev.reason)))
        watch_session_options(session, ledger, witness, turn_detector=turn_detector)
        watch_session_say(session, captured.get("rt_tts", kit.tts), kit.handles)
        watch_agent(agent, context.raised, kit.handles, on_update_options=agent_options_handler)
        active_memory.seed(list(agent.chat_ctx.items))
        clean_kwargs = {k: v for k, v in kwargs.items() if k not in _ROOM_START_KWARGS}
        try:
            result = await orig_start(session, agent, *args, **clean_kwargs)
        finally:
            started_done.set()
        return result

    stack.enter_context(VirtualEnv())
    stack.enter_context(seams.bind_job_context(vctx))
    stack.enter_context(seams.patch_agent_session(_on_init, _on_start))

    context.raised.tool_errors = witness.exceptions
    context.raised.control = (lk.StopResponse,)

    prewarm_fn = resolve_entrypoint(case.prewarm) if case.prewarm is not None else server_prewarm

    async def _run_entry() -> Any:
        if prewarm_fn is not None:
            await call_guarded(prewarm_fn, vctx.proc)
        return await call_guarded(entry_fn, vctx)

    entry_task: asyncio.Task[Any] = asyncio.create_task(_run_entry())
    try:
        await await_ready(
            entry_task,
            ready,
            timeout=case.drain_timeout,
            not_called="entrypoint returned without calling AgentSession.start()",
            timed_out=(
                f"entrypoint did not call AgentSession.start() within {case.drain_timeout:g} s"
            ),
        )

        session: lk.AgentSession[Any] = captured["session"]
        agent: lk.Agent = captured["agent"]
        scenario = _header(
            case,
            found_tools,
            starting_history(agent.chat_ctx.items),
            substituted=substituted,
            session=session,
            realtime_turn_detection=captured.get("realtime_turn_detection"),
        )
    except BaseException:
        if not entry_task.done():
            cancel(entry_task)
            await asyncio.gather(entry_task, return_exceptions=True)
        raise

    entry_exc_captured = False

    def _capture_entry_exception() -> None:
        nonlocal entry_exc_captured
        if entry_exc_captured or not entry_task.done() or entry_task.cancelled():
            return
        exc = entry_task.exception()
        if exc is not None:
            entry_exc_captured = True
            if isinstance(exc, CaseRefused):
                raise exc
            if isinstance(exc, SystemExit):
                raise CaseRefused(f"entrypoint called sys.exit({exc.code!r})") from exc
            context.raised.capture(exc, where="entrypoint")

    async def on_start() -> None:
        proceed.set()
        started_task: asyncio.Task[bool] = asyncio.create_task(started_done.wait())
        await asyncio.wait(
            {started_task, entry_task},
            timeout=case.drain_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        cancel(started_task)
        _capture_entry_exception()

    async def teardown_entrypoint() -> None:
        await vctx.run_shutdown_callbacks(on_error=context.raised.capture)
        if not entry_task.done():
            cancel(entry_task)
            await asyncio.gather(entry_task, return_exceptions=True)
        else:
            _capture_entry_exception()
        if not harness_errors:
            available = set(found_tools)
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
        after_close_session=teardown_entrypoint,
        on_disconnect=lambda: vctx.room.disconnect_remote(case.participant_identity),
        rt_server=captured.get("rt_server"),
        memory=captured.get("rt_memory"),
        sink=captured.get("rt_sink"),
        close_sync=captured.get("close_rt_sync"),
    )


__all__ = ["start_entrypoint"]
