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
    from ..core.bundle import Bundle, Replay
    from ..core.checker import ContractFailure
    from ..core.context_policy import ContextPolicy, context_op, mark_context
    from ..core.crosscheck import Comparison, CrossCheck, Tolerance
    from ..core.predicate import ExpectationPredicate, Predicate
    from ..core.search.coverage import Exploration
    from ..core.search.results import Plan
    from ..core.search.runner import CaseRefused
    from ..core.temporal import Expectation, expect
    from ..scripted.cassette import CassetteRecorder, RecordedModel
    from ..scripted.http import HttpRequest, HttpRoute
    from ..scripted.playbook import (
        Condition,
        Context,
        NoRule,
        ScriptedModel,
        ToolResult,
        reply,
        tool_failed,
        tool_returned,
        tool_succeeded,
        user_ever_said,
        user_said,
    )
    from ..scripted.releases import UntestedRelease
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
    from .providers import Claim, Policy, Reply, ToolCall, Turn, UserSpeech
    from .scenario import Scenario
    from .sink import ClockedSink
    from .tools import effect_tool, witnessed

__all__ = [
    "BackendError",
    "BackendTimeout",
    "Bundle",
    "Case",
    "CaseRefused",
    "CassetteRecorder",
    "Claim",
    "ClockedSink",
    "Comparison",
    "Condition",
    "Context",
    "ContextPolicy",
    "ContractFailure",
    "CrossCheck",
    "Delay",
    "Effect",
    "Expectation",
    "ExpectationPredicate",
    "Exploration",
    "Fault",
    "HttpRequest",
    "HttpRoute",
    "Intent",
    "InvalidRun",
    "NoRule",
    "Plan",
    "Policy",
    "Predicate",
    "RecordedModel",
    "Replay",
    "Reply",
    "RunResult",
    "Scenario",
    "ScriptedModel",
    "Tolerance",
    "ToolCall",
    "ToolResult",
    "Turn",
    "UntestedRelease",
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
