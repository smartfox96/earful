"""The LiveKit Agents adapter. Needs livekit-agents: pip install "earful[livekit]"."""

from ..scripted.releases import importing as _importing

try:
    import livekit.agents as _lk
except ModuleNotFoundError as exc:
    if (exc.name or "").split(".")[0] != "livekit":
        raise  # livekit-agents is installed; one of its own imports failed
    raise ImportError(
        "earful.livekit needs livekit-agents, which is not installed. "
        'Install it with: pip install "earful[livekit]"'
    ) from exc

with _importing("livekit-agents", _lk.__version__):
    from ..core.backend import BackendError, BackendTimeout, Effect, effect
    from ..core.checker import ContractFailure
    from ..core.context_policy import ContextPolicy, context_op, mark_context
    from ..core.predicate import ExpectationPredicate, Predicate
    from ..core.temporal import Expectation, expect
    from ..scripted.playbook import (
        Condition,
        Context,
        ScriptedModel,
        ToolResult,
        reply,
        tool_failed,
        tool_returned,
        tool_succeeded,
        user_ever_said,
        user_said,
    )
    from .api import (
        WorkersUnavailable,
        cross_check,
        diff,
        explore,
        keep,
        metamorphic,
        record,
        replay,
        run,
    )
    from .harness import Case, Delay, Fault, Intent, InvalidRun, RunResult, run_case
    from .providers import Claim, Policy, Reply, ToolCall, UserSpeech
    from .scenario import Scenario
    from .sink import ClockedSink
    from .tools import effect_tool, witnessed

__all__ = [
    "BackendError",
    "BackendTimeout",
    "Case",
    "Claim",
    "ClockedSink",
    "Condition",
    "Context",
    "ContextPolicy",
    "ContractFailure",
    "Delay",
    "Effect",
    "Expectation",
    "ExpectationPredicate",
    "Fault",
    "Intent",
    "InvalidRun",
    "Policy",
    "Predicate",
    "Reply",
    "RunResult",
    "Scenario",
    "ScriptedModel",
    "ToolCall",
    "ToolResult",
    "UserSpeech",
    "WorkersUnavailable",
    "context_op",
    "cross_check",
    "diff",
    "effect",
    "effect_tool",
    "expect",
    "explore",
    "keep",
    "mark_context",
    "metamorphic",
    "record",
    "replay",
    "reply",
    "run",
    "run_case",
    "tool_failed",
    "tool_returned",
    "tool_succeeded",
    "user_ever_said",
    "user_said",
    "witnessed",
]
