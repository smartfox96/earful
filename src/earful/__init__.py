"""Earful: deterministic regression tests for real-time voice agents.
Framework adapters live in ``earful.livekit`` and ``earful.pipecat``."""

from importlib import metadata as _metadata
from typing import TYPE_CHECKING, Any

from . import _adapters
from ._diff_worker import diff_environments
from .core.backend import BackendError, BackendTimeout, Effect, effect
from .core.bundle import Bundle, Replay
from .core.checker import ContractFailure, Report, Verdict, check
from .core.context_policy import ContextPolicy, context_op, mark_context
from .core.crosscheck import Comparison, CrossCheck, Tolerance
from .core.diff import DIFF_ASPECTS, AspectDiff, DiffResult, compare_ledgers, diff_runs
from .core.ledger import ledger_hash
from .core.ledger import read_jsonl as read_ledger
from .core.ledger import write_jsonl as write_ledger
from .core.metamorphic import MetamorphicFinding, MetamorphicReport
from .core.metamorphic import metamorphic as _core_metamorphic
from .core.predicate import ExpectationPredicate, Predicate
from .core.search.coverage import Exploration
from .core.search.results import Plan
from .core.search.runner import CaseRefused
from .core.temporal import Expectation, expect
from .scripted.case import InvalidRun
from .scripted.cassette import CassetteRecorder, RecordedModel
from .scripted.http import HttpRequest, HttpRoute
from .scripted.playbook import NoRule
from .scripted.releases import UntestedRelease
from .scripted.world import Turn

if TYPE_CHECKING:
    from .pytest_plugin import Earful


def __getattr__(name: str) -> Any:
    if name == "Earful":
        from .pytest_plugin import Earful

        return Earful
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def metamorphic(source: Any, run: Any = None, **kwargs: Any) -> MetamorphicReport:
    """Run zero-config metamorphic sweeps on a scenario (or on ``(case_dict, run_fn)``)."""
    if run is not None:
        return _core_metamorphic(source, run, **kwargs)
    adapter, scenario = _adapters.select(source)
    return adapter.metamorphic(scenario, **kwargs)


try:
    __version__ = _metadata.version("earful")
except _metadata.PackageNotFoundError:  # run from a source tree that is not installed
    __version__ = "0+unknown"

__all__ = [
    "DIFF_ASPECTS",
    "AspectDiff",
    "BackendError",
    "BackendTimeout",
    "Bundle",
    "CaseRefused",
    "CassetteRecorder",
    "Comparison",
    "ContextPolicy",
    "ContractFailure",
    "CrossCheck",
    "DiffResult",
    "Earful",
    "Effect",
    "Expectation",
    "ExpectationPredicate",
    "Exploration",
    "HttpRequest",
    "HttpRoute",
    "InvalidRun",
    "MetamorphicFinding",
    "MetamorphicReport",
    "NoRule",
    "Plan",
    "Predicate",
    "RecordedModel",
    "Replay",
    "Report",
    "Tolerance",
    "Turn",
    "UntestedRelease",
    "Verdict",
    "__version__",
    "check",
    "compare_ledgers",
    "context_op",
    "diff_environments",
    "diff_runs",
    "effect",
    "expect",
    "ledger_hash",
    "mark_context",
    "metamorphic",
    "read_ledger",
    "write_ledger",
]
