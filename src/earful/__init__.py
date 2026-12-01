"""Earful: deterministic regression tests for real-time voice agents.
Framework adapters live in ``earful.livekit`` and ``earful.pipecat``."""

from importlib import metadata as _metadata
from typing import Any

from . import _adapters
from ._diff_worker import diff_environments
from .core.backend import BackendError, BackendTimeout, Effect, effect
from .core.checker import ContractFailure, Report, Verdict, check
from .core.context_policy import ContextPolicy, context_op, mark_context
from .core.diff import DIFF_ASPECTS, AspectDiff, DiffResult, compare_ledgers, diff_runs
from .core.ledger import ledger_hash
from .core.ledger import read_jsonl as read_ledger
from .core.ledger import write_jsonl as write_ledger
from .core.metamorphic import MetamorphicFinding, MetamorphicReport
from .core.metamorphic import metamorphic as _core_metamorphic
from .core.predicate import ExpectationPredicate, Predicate
from .core.temporal import Expectation, expect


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
    "ContextPolicy",
    "ContractFailure",
    "DiffResult",
    "Effect",
    "Expectation",
    "ExpectationPredicate",
    "MetamorphicFinding",
    "MetamorphicReport",
    "Predicate",
    "Report",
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
