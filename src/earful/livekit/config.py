"""The session configuration and scenario header."""

from __future__ import annotations

import copy
from typing import Any

import livekit.agents as lk
from livekit.agents.utils import is_given

from ..core.backend import Effect, current_tool
from ..core.ledger import Ledger
from ..core.timebase import to_us
from ..scripted.header import declarations
from . import seams, tools
from .case import Case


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
    witness: Any,
    *,
    allow_provider_substitution: bool = False,
) -> None:
    """Record runtime ``session.update_options`` changes and refuse unsupported modes."""
    orig_update = seams.field(session, "update_options")
    if callable(orig_update):
        active = _effective_session(session)

        def _update_options(*args: Any, **kwargs: Any) -> Any:
            td = kwargs.get("turn_detection", seams.NOT_GIVEN)
            if is_given(td) and (
                td == "manual" or (not allow_provider_substitution and td not in (None, "vad"))
            ):
                if witness.refusal is None:
                    witness.refusal = (
                        f"session.update_options(turn_detection={td!r}): Earful scripts the VAD, "
                        "and runs only the framework's default on it (None or 'vad')"
                    )
                return None
            result = orig_update(*args, **kwargs)
            now = _effective_session(session)
            changed = {k: v for k, v in now.items() if active.get(k) != v}
            active.update(now)
            if changed and ledger.events:
                ledger.append("application", "app.config_changed", what="options", session=changed)
            return result

        setattr(session, "update_options", _update_options)  # noqa: B010 - instance wrapper

    orig_aclose = seams.field(session, "aclose")
    if callable(orig_aclose):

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

        setattr(session, "aclose", _aclose)  # noqa: B010 - instance wrapper


def _effects(case: Case, tools_found: dict[str, Effect | None]) -> dict[str, Effect]:
    at_the_tool = {name: found for name, found in tools_found.items() if found is not None}
    return {**at_the_tool, **case.effects}


def _header(
    case: Case,
    tools_found: dict[str, Effect | None],
    history: list[dict[str, Any]],
    *,
    substituted: dict[str, str] | None = None,
    session: lk.AgentSession[Any] | None = None,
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
            "extra_options": {
                **{name: off for name, off in _switches(case).items() if not off},
                **{
                    name: tools.json_value(case.session_kwargs[name])
                    for name in sorted(case.session_kwargs)
                },
            },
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
