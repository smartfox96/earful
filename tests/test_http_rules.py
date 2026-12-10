"""HTTP route validation, fault-table coverage, search placement, stored-case refusal, and
documentation sync. Needs no HTTP client library so it runs in every environment."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from earful.core import case as cases
from earful.core import case_rules as rules
from earful.core.search.space import provider_fault_specs
from earful.scripted.http import HttpRoute, check_http_routes

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "kw",
    [
        {"url": ""},
        {"method": ""},
        {"intent": ""},
        {"tools": "tool"},
        {"status": 600},
        {"error_status": 99},
        {"latency": -1},
    ],
)
def test_route_validation(kw: dict[str, Any]):
    with pytest.raises(ValueError):
        check_http_routes([HttpRoute(**{"method": "GET", "url": "/ok", **kw})])


def test_every_fault_kind_has_a_row_or_a_refusal_on_an_http_route_or_never_reaches_one():
    rows = {row.of for row in rules.HTTP_FAULTS}
    assert rows | set(rules.NOT_ON_HTTP) == {*cases.ALL_FAULT_KINDS, "backend.latency"}
    assert not rows & set(rules.NOT_ON_HTTP)
    refused = {row.of for row in rules.HTTP_FAULTS if row.refused}
    assert refused == {"backend.timeout", "client.duplicate_write"}
    assert all(rules.http_refusal(of) for of in refused)


def test_the_docs_table_is_the_codes():
    page = (ROOT / "docs" / "testing.md").read_text()
    assert rules.http_table_markdown() in page


def _ledger(*, http_write: bool):
    """A run.start, then one write: made by an HTTP request or by effect()."""
    events = [{"seq": 0, "t_us": 0, "kind": "run.start", "source": "harness", "data": {}}]
    write = {"request": 1, "intent": "book", "tool": 1, "latency_us": 0}
    if http_write:
        request = {"request": 1, "intent": "book", "tool": 1, "client": "aiohttp", "connection": 1}
        events.append({"seq": 1, "t_us": 0, "kind": "http.requested", "data": request})
        write["http"] = 1
    events.append({"seq": 2, "t_us": 0, "kind": "effect.requested", "data": write})
    return events


def test_the_search_adds_the_tables_rows_to_an_http_write_and_unchanged_kinds_elsewhere():
    every = tuple(cases.ALL_FAULT_KINDS)
    on_http = cases.backend_kinds(_ledger(http_write=True), every)[1]
    assert set(on_http) == {of for of in rules.http_write_faults() if of.startswith("backend.")}
    assert set(on_http) == {
        "backend.error",
        "backend.stall",
        "backend.drop",
        "backend.applied_then_error",
    }
    on_effect = cases.backend_kinds(_ledger(http_write=False), every)[1]
    assert on_effect == ["backend.error", "backend.timeout", "backend.drop"]
    case = {"speeches": [], "faults": []}
    placed = {of for of, _, _ in provider_fault_specs(case, _ledger(http_write=True), every)}
    assert {"http.connection_reset", "http.connection_aborted", "http.connection_refused"} <= placed
    assert "client.duplicate_write" not in placed


def test_a_stored_case_with_a_refused_kind_on_an_http_write_is_refused_on_read():
    case = {"faults": [{"of": "backend.timeout", "nth": 1, "us": 100_000}]}
    refusal = cases.refused_on_http(case, _ledger(http_write=True))
    assert refusal is not None and refusal.startswith(rules.http_refusal("backend.timeout"))
    assert cases.refused_on_http(case, _ledger(http_write=False)) is None
    old = [e for e in _ledger(http_write=True)]  # a ledger from before the link
    del old[1]["data"]["client"], old[1]["data"]["connection"], old[2]["data"]["http"]
    assert cases.refused_on_http(case, old) is not None


@pytest.mark.parametrize(
    ("of", "seconds"),
    [("backend.timeout", 0.1), ("client.duplicate_write", None)],
)
def test_an_http_only_case_refuses_timeout_and_duplicate_write_at_validation(of, seconds):
    from earful.core.backend import Effect
    from earful.scripted import patches
    from earful.scripted.case import Case, Fault, Intent, check_case
    from earful.scripted.env import VirtualEnv

    pure_http = Case(
        "http-only",
        policy=lambda _ctx: None,
        http=[HttpRoute("POST", "https://api.example/book", intent="book")],
        faults=[Fault(of, 1, seconds)],
    )
    with pytest.raises(ValueError, match=r"is refused on an HTTP route"):
        check_case(pure_http)

    # Mixed cases (having an Effect or an extra non-HTTP Intent) defer refusal to runtime.
    mixed_effect = Case(
        "mixed",
        policy=lambda _ctx: None,
        http=[HttpRoute("POST", "https://api.example/book", intent="book")],
        effects={"other": Effect("other")},
        faults=[Fault(of, 1, seconds)],
    )
    check_case(mixed_effect)

    mixed_intent = Case(
        "mixed-intent",
        policy=lambda _ctx: None,
        http=[HttpRoute("POST", "https://api.example/book", intent="book")],
        intents=[Intent("other", tools=("other",))],
        faults=[Fault(of, 1, seconds)],
    )
    check_case(mixed_intent)

    # VirtualEnv scrubs host proxy vars via Patches.delitem and restores them on exit.
    import os

    with patches.scope() as outer:
        outer.setitem(os.environ, "HTTPS_PROXY", "http://host-proxy.example:8080")
        with VirtualEnv():
            assert "HTTPS_PROXY" not in os.environ
        assert os.environ["HTTPS_PROXY"] == "http://host-proxy.example:8080"
