"""The session configuration and scenario header."""

from __future__ import annotations

import copy
import functools
from typing import Any

import livekit.agents as lk
from livekit.agents.utils import is_given

from ..core.backend import Effect, current_tool
from ..core.ledger import Ledger
from ..core.search import CaseRefused
from ..core.timebase import to_us
from ..scripted.header import declarations
from . import options, seams, tools
from .case import Case
from .substitution import describe_provider


def _session_kwargs(case: Case) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "turn_handling": {
            # The default turn detector is an acoustic model: synthetic audio cannot fire it.
            "turn_detection": None,
            "endpointing": lk.EndpointingOptions(
                min_delay=case.min_endpointing_delay, max_delay=case.max_endpointing_delay
            ),
            "interruption": lk.InterruptionOptions(
                enabled=case.allow_interruptions,
                # The other mode is a model reached over the network.
                mode="vad",
                min_duration=case.min_interruption_duration,
                false_interruption_timeout=case.false_interruption_timeout,
            ),
            "preemptive_generation": {"enabled": case.preemptive_generation},
        },
        "aec_warmup_duration": None,
    }
    kwargs.update(case.session_kwargs)
    if "userdata" in kwargs:
        try:
            kwargs["userdata"] = copy.deepcopy(kwargs["userdata"])
        except Exception as exc:
            raise ValueError(f"session userdata cannot be copied for each run: {exc}") from exc
    return kwargs


def _declared_session(case: Case) -> dict[str, int | None]:
    return {
        "min_interruption_duration_us": to_us(case.min_interruption_duration),
        "false_interruption_timeout_us": to_us(case.false_interruption_timeout),
        "min_endpointing_delay_us": to_us(case.min_endpointing_delay),
        "max_endpointing_delay_us": to_us(case.max_endpointing_delay),
    }


def _switches(case: Case) -> dict[str, bool]:
    """The Case's on and off options, which the header lists among the extra ones when off."""
    return {
        "allow_interruptions": case.allow_interruptions,
        "preemptive_generation": case.preemptive_generation,
    }


def _effective_session(session: lk.AgentSession[Any]) -> dict[str, int | bool | None]:
    interruption, endpointing = session.options.interruption, session.options.endpointing

    def us(value: float | None) -> int | None:
        return None if value is None else to_us(value)

    return {
        "min_interruption_duration_us": us(interruption["min_duration"]),
        "false_interruption_timeout_us": us(interruption["false_interruption_timeout"]),
        "min_endpointing_delay_us": us(endpointing["min_delay"]),
        "max_endpointing_delay_us": us(endpointing["max_delay"]),
        "allow_interruptions": interruption["enabled"],
        "preemptive_generation": session.options.preemptive_generation["enabled"],
    }


def watch_session_options(
    session: lk.AgentSession[Any],
    ledger: Ledger,
    witness: tools.ToolWitness,
    *,
    turn_detector: Any = None,
) -> None:
    """Record runtime ``session.update_options`` changes and refuse unsupported modes. With
    ``turn_detector`` a detector the application sets is replaced by it, and the event says
    so; without, it is refused."""
    active = _effective_session(session)

    def _update_options(orig_update: Any, *args: Any, **kwargs: Any) -> Any:
        td = kwargs.get("turn_detection", seams.NOT_GIVEN)
        substituted: dict[str, str] = {}
        if is_given(td) and td not in (None, "vad") and td is not turn_detector:
            if td == "manual" or turn_detector is None:
                if witness.refusal is None:
                    witness.refusal = (
                        f"session.update_options(turn_detection={td!r}): Earful scripts the "
                        "VAD, and runs only the framework's default on it (None or 'vad')"
                    )
                return None
            substituted["turn_detection"] = describe_provider(td)
            kwargs["turn_detection"] = turn_detector
        result = orig_update(*args, **kwargs)
        now = _effective_session(session)
        changed = {k: v for k, v in now.items() if active.get(k) != v}
        active.update(now)
        if (changed or substituted) and ledger.events:
            extra = {"substituted": substituted} if substituted else {}
            ledger.append(
                "application", "app.config_changed", what="options", session=changed, **extra
            )
        return result

    def _make_update(orig_update: Any) -> Any:
        return functools.partial(_update_options, orig_update)

    seams.wrap_session_update_options(session, _make_update)

    def _make_aclose(orig_aclose: Any) -> Any:
        async def _aclose(*args: Any, **kwargs: Any) -> Any:
            tool_id = current_tool.get()
            if tool_id is None:
                return await orig_aclose(*args, **kwargs)
            tool_name = witness.name_of(tool_id) or f"tool #{tool_id}"
            if witness.refusal is None:
                witness.refusal = (
                    f"tool {tool_name!r} awaited session.aclose(), which interrupts speech and "
                    "deadlocks waiting for the tool itself to finish; call session.shutdown() "
                    "instead"
                )
            raise RuntimeError(witness.refusal)

        return _aclose

    seams.wrap_session_aclose(session, _make_aclose)


def make_agent_options_handler(
    ledger: Ledger,
    witness: tools.ToolWitness,
    *,
    entrypoint: bool,
    substituted: dict[str, str] | None = None,
    is_realtime: Any = None,
) -> Any:
    """Intercept ``Agent.update_options`` (1.8+/1.9+) to substitute providers or refuse."""

    def _on_update(
        agent: lk.Agent, agent_name: str, orig_update: Any, *args: Any, **kwargs: Any
    ) -> Any:
        _ = agent
        expressive = kwargs.get("expressive", seams.NOT_GIVEN)
        if is_given(expressive) and bool(expressive):
            msg = f"{agent_name}.update_options(expressive=...): {options.REFUSED['expressive']}"
            if witness.refusal is None:
                witness.refusal = msg
            raise CaseRefused(msg)
        if not entrypoint:
            for opt in ("stt", "vad", "llm", "tts"):
                if opt in kwargs and is_given(kwargs[opt]):
                    msg = (
                        f"{agent_name}.update_options({opt}=...) "
                        f"{options.AGENT_REFUSED[opt]}. "
                        "use Case(entrypoint=...) to virtualize providers in place"
                    )
                    if witness.refusal is None:
                        witness.refusal = msg
                    raise CaseRefused(msg)
            return orig_update(*args, **kwargs)
        changed_sub: dict[str, str] = {}
        clean = dict(kwargs)
        rt_now = bool(is_realtime()) if callable(is_realtime) else False
        for opt in ("stt", "vad", "llm", "tts"):
            if opt not in clean or not is_given(clean[opt]):
                continue
            val = clean.pop(opt)
            if val is None:
                continue
            if opt == "llm" and seams.is_realtime_model(val) != rt_now:
                direction = "realtime" if seams.is_realtime_model(val) else "cascade"
                msg = (
                    f"{agent_name}.update_options(llm=...) switches to a {direction} model "
                    "mid-run, which Earful does not model"
                )
                if witness.refusal is None:
                    witness.refusal = msg
                raise CaseRefused(msg)
            key = (
                f"{agent_name}.realtime_model"
                if (opt == "llm" and rt_now)
                else f"{agent_name}.{opt}"
            )
            desc = describe_provider(val)
            changed_sub[key] = desc
            if substituted is not None:
                substituted[key] = desc
        if changed_sub and ledger.events:
            ledger.append(
                "application",
                "app.config_changed",
                what="options",
                session={},
                substituted=changed_sub,
            )
        if clean or args:
            return orig_update(*args, **clean)
        return None

    return _on_update


def _effects(case: Case, tools_found: dict[str, Effect | None]) -> dict[str, Effect]:
    at_the_tool = {name: found for name, found in tools_found.items() if found is not None}
    return {**at_the_tool, **case.effects}


def _extra_options(
    case: Case,
    session: lk.AgentSession[Any] | None,
    *,
    realtime_turn_detection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The switches off, and the further options: as the application's session holds them,
    or as the case gives them to the session Earful builds."""
    if session is not None:
        held = _effective_session(session)
        out: dict[str, Any] = {name: held[name] for name in _switches(case) if held[name] is False}
    else:
        out = {
            **{name: off for name, off in _switches(case).items() if not off},
            **{
                name: tools.json_value(case.session_kwargs[name])
                for name in sorted(case.session_kwargs)
            },
        }
    if realtime_turn_detection is not None:
        out["realtime_turn_detection"] = realtime_turn_detection
    return out


def _header(
    case: Case,
    tools_found: dict[str, Effect | None],
    history: list[dict[str, Any]],
    *,
    substituted: dict[str, str] | None = None,
    session: lk.AgentSession[Any] | None = None,
    realtime_turn_detection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effects = _effects(case, tools_found)
    header = declarations(case, tools_found, effects)
    if history:
        header["history"] = history
    if substituted:
        header["substituted"] = dict(substituted)
    session_fields = (
        {
            "min_interruption_duration_us": _effective_session(session)[
                "min_interruption_duration_us"
            ],
            "false_interruption_timeout_us": _effective_session(session)[
                "false_interruption_timeout_us"
            ],
            "min_endpointing_delay_us": _effective_session(session)["min_endpointing_delay_us"],
            "max_endpointing_delay_us": _effective_session(session)["max_endpointing_delay_us"],
        }
        if session is not None
        else _declared_session(case)
    )
    min_ep = session_fields["min_endpointing_delay_us"] or 0
    turn_det = (substituted or {}).get("turn_detection")
    return {
        **header,
        "session": {
            **session_fields,
            # A turn ends once the VAD's silence and the endpointing delay have both passed.
            "turn_end_delay_us": max(to_us(case.vad_min_silence), min_ep),
            "turn_detection": turn_det,
            "extra_options": _extra_options(
                case, session, realtime_turn_detection=realtime_turn_detection
            ),
        },
        "providers": {
            "vad": {
                "min_speech_us": to_us(case.vad_min_speech),
                "min_silence_us": to_us(case.vad_min_silence),
            },
            "tts": {
                "seconds_per_letter_us": to_us(case.seconds_per_letter),
                "ttfb_us": to_us(case.tts_ttfb),
                **(
                    {"chunk_interval_us": round(20_000 / case.tts_synthesis_rate)}
                    if case.tts_synthesis_rate != 2.0
                    else {}
                ),
            },
            "sink": {"can_pause": case.sink_can_pause},
            "backend": {"mode": case.backend_mode},
        },
    }
