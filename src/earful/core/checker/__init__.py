"""The contract checker: decides the seven contracts of docs/contracts.md from a ledger."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from importlib import import_module
from typing import TYPE_CHECKING, Any

from ..fault_targets import fault_targets
from ..ledger import session_scope
from ..schema import validity
from .contracts import DECLARED
from .l1 import open_deadline
from .policy import PolicyError, parse_all
from .report import (
    CONTRACTS,
    FAIL,
    NOT_EXERCISED,
    PASS,
    UNOBSERVABLE,
    ContractFailure,
    ContractResult,
    Finding,
    Report,
    Verdict,
)
from .view import View

if TYPE_CHECKING:
    from ..temporal import Expectation

_CHECKS: dict[str, Callable[[View, Any], ContractResult]] = {
    name: import_module(f"{__name__}.{name.lower()}").check for name in DECLARED
}


def _check_expectations(
    events: list[dict[str, Any]], expectations: Sequence[Expectation]
) -> ContractResult:
    verdicts = tuple(exp.evaluate(events) for exp in expectations)
    outcomes = {v.outcome for v in verdicts}
    outcome = next((o for o in (FAIL, UNOBSERVABLE, PASS) if o in outcomes), NOT_EXERCISED)
    return ContractResult("expect", outcome, {}, verdicts)


def check(
    events: list[dict[str, Any]],
    *,
    expect: Sequence[Expectation] = (),
) -> Report:
    """Check every contract against one run's ledger; an invalid run yields no results.

    Raises ``PolicyError`` for a declared policy value its contract does not define.
    """
    reasons = validity(events)
    run = events[0].get("run") if events and isinstance(events[0], dict) else None
    data = events[0].get("data") if events and isinstance(events[0], dict) else None
    scope = session_scope(data) if isinstance(data, dict) else ""
    pending, unapplied = _left(events)
    targets = fault_targets(events)
    retries = tuple(
        f"http {info['request']} ({info.get('method', '?')} {info.get('url', '?')}) "
        f"retried http {info['retry_of']} via {info.get('client') or 'client'}"
        for event in events
        if isinstance(event, dict) and event.get("kind") == "http.requested"
        for info in [event.get("data")]
        if isinstance(info, dict)
        and isinstance(info.get("request"), int)
        and isinstance(info.get("retry_of"), int)
    )
    errors = tuple(
        f"Tool {info['name']} raised {info['error']}: {info['message']}"
        for event in events
        if isinstance(event, dict) and event.get("kind") == "tool.raised"
        for info in [event.get("data")]
        if isinstance(info, dict)
        and all(isinstance(info.get(key), str) for key in ("name", "error", "message"))
    )
    app_errors = tuple(
        f"{info['where']} raised {info['error']}: {info['message']}"
        for event in events
        if isinstance(event, dict) and event.get("kind") == "app.raised"
        for info in [event.get("data")]
        if isinstance(info, dict)
        and isinstance(info.get("where"), str)
        and isinstance(info.get("message"), str)
    )
    if reasons:
        return Report(
            run=run,
            valid=False,
            invalid=tuple(reasons),
            results={},
            session_scope=scope,
            tool_errors=errors,
            app_errors=app_errors,
            pending=pending,
            unapplied=unapplied,
            fault_targets=targets,
            http_retries=retries,
        )
    view = View(events)
    results = judge(events, view)
    if expect:
        results["expect"] = _check_expectations(events, expect)
    return Report(
        run=run,
        valid=True,
        invalid=(),
        results=results,
        tool_errors=errors,
        app_errors=app_errors,
        unheard=tuple(
            f"speech {s.index} ({s.transcript!r}) reached no recognizer" for s in view.unheard
        ),
        session_scope=scope,
        pending=pending,
        unapplied=unapplied,
        fault_targets=targets,
        http_retries=retries,
    )


def judge(events: list[dict[str, Any]], view: View | None = None) -> dict[str, ContractResult]:
    """Every contract's result on ``events``, whether or not the run is valid."""
    policies = parse_all(events[0]["data"]["contracts"])
    view = view if view is not None else View(events)
    return {name: check(view, policies[name]) for name, check in _CHECKS.items()}


def _left(events: list[dict[str, Any]]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What run.end lists as left running, and as declared but never applied."""
    end = events[-1] if events and isinstance(events[-1], dict) else {}
    data = end.get("data") if end.get("kind") == "run.end" else None
    if not isinstance(data, dict):
        return (), ()
    pending, unapplied = data.get("pending", []), data.get("unapplied", [])
    return (
        tuple(p for p in pending if isinstance(p, str)) if isinstance(pending, list) else (),
        tuple(u for u in unapplied if isinstance(u, str)) if isinstance(unapplied, list) else (),
    )


__all__ = [
    "CONTRACTS",
    "FAIL",
    "NOT_EXERCISED",
    "PASS",
    "UNOBSERVABLE",
    "ContractFailure",
    "ContractResult",
    "Finding",
    "PolicyError",
    "Report",
    "Verdict",
    "View",
    "check",
    "judge",
    "open_deadline",
]
