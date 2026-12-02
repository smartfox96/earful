"""Run an unmodified LiveKit ``entrypoint(ctx)`` inside ``VirtualJobContext`` with
single-seam ``AgentSession`` and ``Agent`` provider/turn-detector interception."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Any

import livekit.agents as lk
from livekit.agents.utils import is_given

from ..core.backend import Effect
from ..core.search import CaseRefused
from ..core.timebase import to_us
from ..scripted.ceilings import cancel
from ..scripted.kernel.ports import Ended, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.realtime import ScriptedRealtimeServer
from . import seams, tools
from .case import Case
from .config import _header, watch_session_options
from .container import VirtualEnv, VirtualJobContext
from .memory import Memory, watch_agent, watch_session_events
from .providers import starting_history
from .realtime import ScriptedRealtimeModel
from .seams import TranscriptSynchronizer
from .substitution import (
    ScriptedTurnDetector,
    describe_provider,
    substitute_agent_providers,
    substitute_session_kwargs,
)
from .voice import watch_session_say
from .wiring import NullTextOutput, build_kit, session_ports
from .witness import _tap

_ROOM_START_KWARGS = ("room", "room_options", "room_input_options", "room_output_options")


def _resolve_entrypoint(entrypoint: Callable[[Any], Any] | str) -> Callable[[Any], Any]:
    if not isinstance(entrypoint, str):
        return entrypoint
    module_name, sep, attr = entrypoint.partition(":")
    if not sep or not module_name or not attr:
        raise CaseRefused(f"entrypoint must be named as module:function, got {entrypoint!r}")
    try:
        target = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise CaseRefused(f"cannot import entrypoint {entrypoint!r}: {exc}") from exc
    if not callable(target):
        raise CaseRefused(f"entrypoint {entrypoint!r} is not callable")
    return target


async def start_entrypoint(
    case: Case,
    context: RunContext,
    witness: tools.ToolWitness,
    stack: AsyncExitStack,
) -> RunPorts:
    """Launch ``case.entrypoint`` inside ``VirtualEnv`` + ``VirtualJobContext`` up to
    ``AgentSession.start()``, then return ``RunPorts`` ready for ``run.start`` and driving."""
    assert case.entrypoint is not None
    entry_fn = _resolve_entrypoint(case.entrypoint)
    ledger, harness_errors, world_origin = context.ledger, context.errors, context.origin
    kit = build_kit(case, context)
    turn_detector = ScriptedTurnDetector(
        ledger=ledger, early_eou=kit.faults.early_eou, late_eou=kit.faults.late_eou
    )

    substituted: dict[str, str] = {}
    found_tools: dict[str, Effect | None] = {}
    checked: list[lk.Agent] = []
    captured: dict[str, Any] = {}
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
        job_metadata=case.job_metadata,
        participant_identity=case.participant_identity,
        participant_attributes=case.participant_attributes,
        ledger=ledger,
        on_close=_finish_closed,
    )

    def _prepare_agent(agent: lk.Agent) -> None:
        if any(agent is seen for seen in checked):
            return
        checked.append(agent)
        substitute_agent_providers(agent, substituted, turn_detector)
        found_tools.update(tools.witness_agent_tools_sync(agent))
        watch_agent(agent, context.raised, kit.handles)

    def _on_init(session: Any, orig_init: Any, *args: Any, **kwargs: Any) -> None:
        raw_llm = kwargs.get("llm", seams.NOT_GIVEN)
        is_realtime = is_given(raw_llm) and raw_llm is not None and seams.is_realtime_model(raw_llm)
        if is_realtime:
            substituted["realtime_model"] = describe_provider(raw_llm)
            for opt in ("stt", "tts", "vad"):
                if opt in kwargs and is_given(kwargs[opt]) and kwargs[opt] is not None:
                    substituted[opt] = describe_provider(kwargs[opt])
            rt_server = ScriptedRealtimeServer(
                ledger,
                case.policy,
                harness_errors,
                case.speeches,
                world_origin,
                faults=kit.faults,
                seconds_per_letter=case.seconds_per_letter,
                tts_ttfb=case.tts_ttfb,
                tts_synthesis_rate=case.tts_synthesis_rate,
                vad_min_speech_us=to_us(case.vad_min_speech),
                vad_min_silence_us=to_us(case.vad_min_silence),
            )
            rt_memory = Memory(rt_server.replies, kit.handles, rt_server.delivered)
            rt_model = ScriptedRealtimeModel(rt_server, world_origin, rt_memory, kit.handles)
            rt_sink = case.sink(ledger, rt_server.table, can_pause=case.sink_can_pause)
            rt_sync = TranscriptSynchronizer(
                next_in_chain_audio=rt_sink, next_in_chain_text=NullTextOutput()
            )
            captured["rt_server"] = rt_server
            captured["rt_memory"] = rt_memory
            captured["rt_sink"] = rt_sink
            captured["rt_sync"] = rt_sync
            kwargs.pop("turn_detection", None)
            kwargs["turn_handling"] = {
                "turn_detection": "realtime_llm",
                "interruption": lk.InterruptionOptions(
                    enabled=kwargs.pop("allow_interruptions", True),
                    mode="vad",
                    min_duration=kwargs.pop(
                        "min_interruption_duration", case.min_interruption_duration
                    ),
                    false_interruption_timeout=kwargs.pop(
                        "false_interruption_timeout", case.false_interruption_timeout
                    ),
                ),
            }
            kwargs["vad"] = None
            kwargs["stt"] = None
            kwargs["llm"] = rt_model
            kwargs["tts"] = None
            kwargs["aec_warmup_duration"] = None
            orig_init(session, *args, **kwargs)
            session.input.audio = kit.microphone
            session.output.audio = rt_sync.audio_output
            session.output.transcription = rt_sync.text_output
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
        session.input.audio = kit.microphone
        session.output.audio = kit.sync.audio_output
        session.output.transcription = kit.sync.text_output
        watch_session_events(session, context.raised)
        captured["session"] = session

    async def _on_start(
        session: Any, orig_start: Any, agent: lk.Agent, *args: Any, **kwargs: Any
    ) -> Any:
        captured["session"] = session
        captured["agent"] = agent
        substitute_agent_providers(agent, substituted, turn_detector)
        if any(k == "turn_detection" or k.endswith(".turn_detection") for k in substituted):
            kit.vad.clear_turn_faults()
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
        watch_session_options(session, ledger, witness, allow_provider_substitution=True)
        if "rt_server" not in captured:
            watch_session_say(session, kit.tts, kit.handles)
        watch_agent(agent, context.raised, kit.handles)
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

    async def _run_entry() -> Any:
        res = entry_fn(vctx)
        if asyncio.iscoroutine(res):
            return await res
        return res

    entry_task: asyncio.Task[Any] = asyncio.create_task(_run_entry())
    ready_task: asyncio.Task[bool] = asyncio.create_task(ready.wait())
    done, _ = await asyncio.wait(
        {ready_task, entry_task}, timeout=case.drain_timeout, return_when=asyncio.FIRST_COMPLETED
    )
    cancel(ready_task)
    if entry_task in done and not ready.is_set():
        exc = entry_task.exception()
        if exc is not None:
            raise exc
        raise CaseRefused("entrypoint returned without calling AgentSession.start()")
    if not ready.is_set():
        cancel(entry_task)
        raise CaseRefused(
            f"entrypoint did not call AgentSession.start() within {case.drain_timeout:g} s"
        )

    session: lk.AgentSession[Any] = captured["session"]
    agent: lk.Agent = captured["agent"]
    scenario = _header(
        case,
        found_tools,
        starting_history(agent.chat_ctx.items),
        substituted=substituted,
        session=session,
    )

    entry_exc_captured = False

    def _capture_entry_exception() -> None:
        nonlocal entry_exc_captured
        if entry_exc_captured or not entry_task.done() or entry_task.cancelled():
            return
        exc = entry_task.exception()
        if exc is not None:
            entry_exc_captured = True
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
        await vctx.run_shutdown_callbacks()
        if not entry_task.done():
            cancel(entry_task)
            await asyncio.gather(entry_task, return_exceptions=True)
        else:
            _capture_entry_exception()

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
        rt_server=captured.get("rt_server"),
        memory=captured.get("rt_memory"),
        sink=captured.get("rt_sink"),
        sync=captured.get("rt_sync"),
    )


__all__ = ["start_entrypoint"]
