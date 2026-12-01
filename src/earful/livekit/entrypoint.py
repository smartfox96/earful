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
from ..scripted.kernel.ports import Ended, FinalHistory, RunPorts
from ..scripted.kernel.run import RunContext
from ..scripted.parties.activity import Observed
from ..scripted.parties.realtime import ScriptedRealtimeServer
from . import seams, tools
from .case import Case
from .config import _header, watch_session_options
from .container import (
    ScriptedTurnDetector,
    VirtualEnv,
    VirtualJobContext,
    describe_provider,
    substitute_agent_providers,
)
from .memory import Handles, Memory, watch_agent, watch_session_events
from .providers import ScriptedLLM, StampedTTS, starting_history
from .realtime import ScriptedRealtimeModel
from .seams import TranscriptSynchronizer, io
from .user import Microphone, ScriptedSTT, ScriptedVAD
from .witness import _tap

_ROOM_START_KWARGS = ("room", "room_options", "room_input_options", "room_output_options")


class _NullTextOutput(io.TextOutput):
    def __init__(self) -> None:
        super().__init__(label="EarfulNullText", next_in_chain=None)

    async def capture_text(self, text: str) -> None:
        pass

    def flush(self) -> None:
        pass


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
    ledger, harness_errors = context.ledger, context.errors
    declared_us, declared_faults = context.declared_us, context.declared_faults
    world_origin = context.origin

    def _int_faults(of: str) -> dict[int, int]:
        return {k: v for k, v in declared_faults(of).items() if v is not None}

    early_eou, late_eou = _int_faults("turn.early_eou"), _int_faults("turn.late_eou")
    vad = ScriptedVAD(
        ledger,
        case.speeches,
        world_origin,
        min_speech_duration=case.vad_min_speech,
        min_silence_duration=case.vad_min_silence,
        early_eou=early_eou,
        late_eou=late_eou,
    )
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
    turn_detector = ScriptedTurnDetector(ledger=ledger, early_eou=early_eou, late_eou=late_eou)
    microphone = Microphone(case.speeches, world_origin)
    sink = case.sink(ledger, tts.table, can_pause=case.sink_can_pause)
    sync = TranscriptSynchronizer(next_in_chain_audio=sink, next_in_chain_text=_NullTextOutput())

    substituted: dict[str, str] = {}
    found_tools: dict[str, Effect | None] = {}
    checked: list[lk.Agent] = []
    captured: dict[str, Any] = {}
    closed: asyncio.Future[Ended] = asyncio.get_running_loop().create_future()
    ready = asyncio.Event()
    proceed = asyncio.Event()
    started_done = asyncio.Event()

    def _finish_closed(reason: str) -> None:
        microphone.close()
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
        watch_agent(agent, context.raised, handles)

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
                seconds_per_letter=case.seconds_per_letter,
                tts_ttfb=case.tts_ttfb,
                ttft_us=declared_us("llm.ttft"),
                duration_us=declared_us("llm.duration"),
                ttfb_us=declared_us("tts.ttfb"),
                trailing_interim=_int_faults("stt.trailing_interim"),
                revise=_int_faults("stt.revise"),
                reconnect_delay=_int_faults("tts.reconnect_delay"),
                early_eou=early_eou,
                late_eou=late_eou,
                vad_min_speech_us=to_us(case.vad_min_speech),
                vad_min_silence_us=to_us(case.vad_min_silence),
            )
            rt_memory = Memory(rt_server.replies, handles, rt_server.delivered)
            rt_model = ScriptedRealtimeModel(rt_server, world_origin, rt_memory, handles)
            rt_sink = case.sink(ledger, rt_server.table, can_pause=case.sink_can_pause)
            rt_sync = TranscriptSynchronizer(
                next_in_chain_audio=rt_sink, next_in_chain_text=_NullTextOutput()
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
            session.input.audio = microphone
            session.output.audio = rt_sync.audio_output
            session.output.transcription = rt_sync.text_output
            watch_session_events(session, context.raised)
            captured["session"] = session
            return

        if "llm" in kwargs and is_given(kwargs["llm"]) and kwargs["llm"] is not None:
            substituted["llm"] = describe_provider(kwargs["llm"])
        for opt in ("stt", "tts", "vad"):
            if opt in kwargs and is_given(kwargs[opt]) and kwargs[opt] is not None:
                substituted[opt] = describe_provider(kwargs[opt])

        # Handle turn_detection passed top-level or inside turn_handling.
        th = kwargs.get("turn_handling")
        if isinstance(th, dict):
            th = dict(th)
            td = th.get("turn_detection", seams.NOT_GIVEN)
            if (
                is_given(td)
                and td not in (None, "vad")
                and not isinstance(td, ScriptedTurnDetector)
            ):
                substituted["turn_detection"] = describe_provider(td)
                th["turn_detection"] = turn_detector
            elif not is_given(td):
                th["turn_detection"] = None
            interruption = th.get("interruption")
            if isinstance(interruption, dict):
                if interruption.get("mode") not in (None, "vad"):
                    th["interruption"] = {**interruption, "mode": "vad"}
            elif interruption is None:
                th["interruption"] = lk.InterruptionOptions(mode="vad")
            kwargs["turn_handling"] = th
        else:
            td = kwargs.pop("turn_detection", seams.NOT_GIVEN)
            if (
                is_given(td)
                and td not in (None, "vad")
                and not isinstance(td, ScriptedTurnDetector)
            ):
                substituted["turn_detection"] = describe_provider(td)
                resolved_td: Any = turn_detector
            else:
                resolved_td = None if not is_given(td) else td
            th_opts: dict[str, Any] = {
                "turn_detection": resolved_td,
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
            if "min_endpointing_delay" in kwargs or "max_endpointing_delay" in kwargs:
                th_opts["endpointing"] = lk.EndpointingOptions(
                    min_delay=kwargs.pop("min_endpointing_delay", case.min_endpointing_delay),
                    max_delay=kwargs.pop("max_endpointing_delay", case.max_endpointing_delay),
                )
            if "preemptive_generation" in kwargs:
                pg = kwargs.pop("preemptive_generation")
                th_opts["preemptive_generation"] = (
                    pg if isinstance(pg, dict) else {"enabled": bool(pg)}
                )
            kwargs["turn_handling"] = th_opts

        kwargs["vad"] = vad
        kwargs["stt"] = stt
        kwargs["llm"] = model
        kwargs["tts"] = tts
        kwargs["aec_warmup_duration"] = None
        orig_init(session, *args, **kwargs)
        session.input.audio = microphone
        session.output.audio = sync.audio_output
        session.output.transcription = sync.text_output
        watch_session_events(session, context.raised)
        captured["session"] = session

    async def _on_start(
        session: Any, orig_start: Any, agent: lk.Agent, *args: Any, **kwargs: Any
    ) -> Any:
        captured["session"] = session
        captured["agent"] = agent
        substitute_agent_providers(agent, substituted, turn_detector)
        if any(k == "turn_detection" or k.endswith(".turn_detection") for k in substituted):
            vad.clear_turn_faults()
        checked.append(agent)
        found_tools.update(tools.witness_session_tools(session))
        found_tools.update(await tools.witness_agent_tools(agent))
        seams.watch_activity_updates(session, _prepare_agent)
        ready.set()
        await proceed.wait()
        active_memory: Memory = captured.get("rt_memory", model.memory)
        _tap(
            session,
            ledger,
            harness_errors,
            checked=checked,
            handles=handles,
            memory=active_memory,
            raised=context.raised,
            allow_provider_substitution=True,
            substituted=substituted,
            turn_detector=turn_detector,
        )
        session.on("close", lambda ev: _finish_closed(seams.close_reason(ev.reason)))
        watch_session_options(session, ledger, witness, allow_provider_substitution=True)
        watch_agent(agent, context.raised, handles)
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

    rt_server: ScriptedRealtimeServer | None = captured.get("rt_server")
    active_memory: Memory = captured.get("rt_memory", model.memory)
    active_sink = captured.get("rt_sink", sink)
    active_sync = captured.get("rt_sync", sync)

    async def start() -> asyncio.Future[Ended]:
        proceed.set()
        started_task: asyncio.Task[bool] = asyncio.create_task(started_done.wait())
        await asyncio.wait(
            {started_task, entry_task},
            timeout=case.drain_timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
        cancel(started_task)
        _capture_entry_exception()
        if rt_server is None:
            stt.begin()
        microphone.open()
        return closed

    async def drain() -> None:
        session.shutdown(drain=True)

    async def close_session(after: str) -> None:
        closing = asyncio.ensure_future(session.aclose())
        finished, _ = await asyncio.wait({closing}, timeout=case.drain_timeout)
        if not finished:
            stuck = await witness.cancel_running(case.drain_timeout)
            if stuck and not harness_errors:
                harness_errors.append(f"tool {', '.join(stuck)} did not stop when cancelled")
            finished, _ = await asyncio.wait({closing}, timeout=case.drain_timeout)
        if finished:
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
            "items": active_memory.items(list(session.history.items)),
        }

    async def close() -> None:
        microphone.close()
        stt.end()
        if not closed.done():
            await close_session("")
        await vctx.run_shutdown_callbacks()
        if not entry_task.done():
            cancel(entry_task)
            await asyncio.gather(entry_task, return_exceptions=True)
        else:
            _capture_entry_exception()
        await active_sync.aclose()
        if active_sync is not sync:
            await sync.aclose()
        context.stamp_errors, context.underruns = active_sink.stamp_errors, active_sink.underruns
        if model.refusal is not None and witness.refusal is None:
            witness.refusal = model.refusal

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
        input_sched = stt.script
        parties = {
            "the scripted user is still to speak": stt.script,
            "the model is answering": model.activity,
            "the voice is synthesizing": tts.activity,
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
