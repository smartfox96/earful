"""Earful: deterministic regression tests for real-time voice agents.
Framework adapters live in ``earful.livekit`` and ``earful.pipecat``."""

from importlib import metadata as _metadata

from .core.backend import BackendError, BackendTimeout, Effect, effect
from .core.checker import ContractFailure, Report, Verdict, check
from .core.context_policy import ContextPolicy, context_op, mark_context
from .core.ledger import ledger_hash
from .core.ledger import read_jsonl as read_ledger
from .core.ledger import write_jsonl as write_ledger
from .core.predicate import ExpectationPredicate, Predicate
from .core.temporal import Expectation, expect

try:
    __version__ = _metadata.version("earful")
except _metadata.PackageNotFoundError:  # run from a source tree that is not installed
    __version__ = "0+unknown"

__all__ = [
    "BackendError",
    "BackendTimeout",
    "ContextPolicy",
    "ContractFailure",
    "Effect",
    "Expectation",
    "ExpectationPredicate",
    "Predicate",
    "Report",
    "Verdict",
    "__version__",
    "check",
    "context_op",
    "effect",
    "expect",
    "ledger_hash",
    "mark_context",
    "read_ledger",
    "write_ledger",
]
