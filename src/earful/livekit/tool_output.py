"""Classify LiveKit tool return values matching ``livekit.agents.voice.generation``."""

from __future__ import annotations

from typing import Any

import livekit.agents as lk

from . import seams


def _plain(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, dict):
        return all(isinstance(k, str) and _plain(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return all(_plain(v) for v in value)
    return False


def unwrap_value(value: Any) -> Any:
    if seams.is_tool_result(value):
        return seams.unwrap_tool_result(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        agents = [item for item in value if isinstance(item, lk.Agent)]
        others = [item for item in value if not isinstance(item, lk.Agent)]
        if len(agents) == 1 and len(others) == 1 and seams.is_tool_result(others[0]):
            unwrapped = [
                seams.unwrap_tool_result(item) if item is others[0] else item for item in value
            ]
            return tuple(unwrapped) if isinstance(value, tuple) else unwrapped
    return value


def _classify_output(output: Any) -> tuple[Any, bool, bool] | None:
    """Match livekit-agents' ``make_tool_output``: ``(shown, is_handoff, reply_required)``,
    or ``None`` when multiple ``Agent`` instances are returned."""
    if isinstance(output, lk.Agent):
        return None, True, False
    if seams.is_tool_result(output):
        req = seams.reply_required(output)
        return seams.unwrap_tool_result(output), False, (True if req is None else bool(req))
    if not isinstance(output, (list, tuple, set, frozenset)):
        req = seams.reply_required(output)
        return output, False, (output is not None if req is None else bool(req))
    agents = [item for item in output if isinstance(item, lk.Agent)]
    others = [item for item in output if not isinstance(item, lk.Agent)]
    if len(agents) > 1:
        return None
    if not agents:
        shown: Any = (
            frozenset(others)
            if isinstance(output, (set, frozenset)) and len(others) > 1
            else others
        )
        return shown, False, True
    if not others:
        return None, True, False
    if len(others) == 1:
        single = others[0]
        if seams.is_tool_result(single):
            req = seams.reply_required(single)
            return seams.unwrap_tool_result(single), True, (True if req is None else bool(req))
        req = seams.reply_required(single)
        return single, True, (single is not None if req is None else bool(req))
    shown = frozenset(others) if isinstance(output, (set, frozenset)) else others
    return shown, True, True


def model_text(value: Any) -> str | None:
    """The text livekit-agents shows the model for a tool's return value, or None for a
    value whose ``str`` is not a stable function of its content."""
    parts = _classify_output(value)
    if parts is None:
        return None
    shown, _, _ = parts
    if shown is None:
        return ""
    if not _plain(shown):
        return None
    return str(shown)


def hands_over(output: Any) -> bool:
    """Whether a tool's return value hands the session to another agent."""
    parts = _classify_output(output)
    return parts is not None and parts[1]


def expects_reply(outcome: Any) -> bool:
    """Whether livekit-agents gives the model another call after a tool ends this way.
    A tool that returns nothing or only an agent, or raises ``StopResponse``, asks for silence."""
    if isinstance(outcome, lk.StopResponse):
        return False
    if isinstance(outcome, BaseException):
        return True
    parts = _classify_output(outcome)
    return True if parts is None else parts[2]
