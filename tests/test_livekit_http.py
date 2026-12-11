"""Whole LiveKit runs whose tools make HTTP calls that run whole against the run's server:
the verdicts the fault table gives on purpose, and what must still fail."""

import pytest

pytest.importorskip("livekit.agents")

import asyncio
import copy
import importlib.util
import sys

import aiohttp
import livekit.agents as lk
from livekit.agents.utils import http_context

from earful.core.checker import a1, policy
from earful.core.checker.view import View
from earful.livekit import (
    Case,
    Condition,
    Fault,
    HttpRoute,
    ScriptedModel,
    UserSpeech,
    run_case,
    tool_returned,
)

URL = "https://bistro.example/bookings/7"
failed = Condition(lambda c: any(r.output == "failed" for r in c.results_of("book")), "failed")


def _case(book, *, method="POST", faults=(), mode="plain", latency=0.0, claim=True, speeches=None):
    class Host(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Take reservations.")

        @lk.function_tool
        async def book(self) -> str:
            """Reserve a table."""
            return await book()

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[None] = lk.AgentSession(llm="openai/gpt-4o-mini")
        await session.start(Host(), room=ctx.room)

    said = {"claims": ["book"]} if claim else {}
    return Case(
        "http",
        entrypoint=entrypoint,
        speeches=speeches or [UserSpeech(0.5, 1.5, "Book a table.")],
        http=[HttpRoute(method, URL, intent="book", tools=("book",), latency=latency)],
        backend_mode=mode,
        faults=list(faults),
        policy=ScriptedModel()
        .when(failed, say="Sorry, the booking system is not answering.")
        .when(tool_returned("book"), say="Your table is booked.", **said)
        .otherwise(call="book"),
    )


def _outcomes(result):
    return {name: r.outcome for name, r in result.report.results.items()}


async def _post(method="POST", headers=None):
    async with aiohttp.ClientSession() as s, s.request(method, URL, json={"p": 2}) as r:
        r.raise_for_status()
        return str((await r.json())["receipt"])


def test_a_reset_before_the_read_with_a_correct_application_passes_a2():
    async def book():
        try:
            return await _post()
        except aiohttp.ClientError:
            return "failed"

    result = run_case(_case(book, faults=[Fault("http.connection_reset", 1)], claim=False))
    assert result.report.valid and _outcomes(result)["A2"] == "pass"


def test_a_put_the_client_library_retries_after_a_drop_or_a_reset_is_one_effect():
    from earful.core.html import render

    for fault in (Fault("backend.drop", 1, 0.5), Fault("http.connection_reset", 1, 0.5)):
        result = run_case(_case(lambda: _post("PUT"), method="PUT", faults=[fault]))
        requested = [e for e in result.events if e["kind"] == "http.requested"]
        assert [e["data"].get("retry_of") for e in requested] == [None, 1], fault
        assert result.report.valid and _outcomes(result)["A2"] == "pass", fault
        assert any("retried http 1 via aiohttp" in line for line in result.report.http_retries)
        assert any(line.startswith("retry  http 2") for line in result.report.lines())
        assert "[retry of http 1 by aiohttp" in render(result.events)


def test_a_post_retried_without_a_key_after_a_reset_with_a_time_fails_a2():
    async def book():
        for _ in range(2):
            try:
                return await _post()
            except aiohttp.ServerDisconnectedError:
                continue
        return "failed"

    result = run_case(_case(book, faults=[Fault("http.connection_reset", 1, 0.1)]))
    commits = [e for e in result.events if e["kind"] == "effect.committed"]
    assert len(commits) == 2 and _outcomes(result)["A2"] == "fail"


def test_an_application_that_ignores_a_500_and_claims_success_fails_a3():
    async def book():
        async with aiohttp.ClientSession() as s, s.post(URL, json={}) as r:
            await r.read()
            return "booked"

    result = run_case(_case(book, faults=[Fault("backend.error", 1)]))
    assert result.report.valid and _outcomes(result)["A3"] == "fail"


def test_an_application_that_never_awaits_its_write_and_claims_success_fails_a3():
    started: list[asyncio.Task[str]] = []

    async def book():
        started.append(asyncio.ensure_future(_post()))
        return "booked"

    result = run_case(_case(book, latency=6.0))
    assert result.report.valid and _outcomes(result)["A3"] == "fail"


def test_livekits_shared_http_session_is_answered_by_the_run():
    async def book():
        async with http_context.http_session().post(URL, json={}) as r:
            return str((await r.json())["receipt"])

    result = run_case(_case(book))
    assert result.report.valid and _outcomes(result)["A2"] == "pass"


def test_every_installed_httpx_family_is_answered_in_a_run():
    name = "httpx" if importlib.util.find_spec("httpx") else "httpx2"
    httpx = pytest.importorskip(name)

    async def book():
        async with httpx.AsyncClient() as c:
            return str((await c.post(URL, json={})).json()["receipt"])

    result = run_case(_case(book))
    (request,) = [e["data"] for e in result.events if e["kind"] == "http.requested"]
    assert request["client"] == f"{name} {httpx.__version__}"
    assert result.report.valid and _outcomes(result)["A2"] == "pass"


def test_a1_cannot_judge_an_http_write_tied_with_a_retirement_only_for_an_unordered_client():
    speeches = [
        UserSpeech(0.5, 1.5, "Book a table."),
        UserSpeech(4.0, 5.0, "Cancel that.", retires=("book",)),
    ]
    events = run_case(_case(_post, speeches=speeches)).events
    point = next(
        e for e in events if e["kind"] == "user.transcript_final" and e["data"]["speech"] == 1
    )
    assert events[0]["data"]["aiohttp_eager_writes"] is (sys.version_info >= (3, 12))
    for client, eager, code in (
        ("httpx 0.28.1", True, "http-write-order"),
        ("httpx2 2.17", False, None),
        ("aiohttp 3.14.5", True, None),
        ("aiohttp 3.14.5", False, "http-write-order"),
        ("aiohttp 3.14.5", None, "http-write-order"),
    ):
        tied = copy.deepcopy(events)
        if eager is None:
            del tied[0]["data"]["aiohttp_eager_writes"]
        else:
            tied[0]["data"]["aiohttp_eager_writes"] = eager
        for event in tied:
            if event["kind"] in ("http.requested", "effect.requested"):
                event["t_us"] = point["t_us"]
            if event["kind"] == "http.requested":
                event["data"]["client"] = client
        # The tie is made by hand, so the ledger is read by the view and A1 alone.
        verdicts = a1.check(View(tied), policy.A1()).verdicts
        codes = [f.code for v in verdicts for f in v.findings if f.code]
        assert codes == ([code] if code else []), client


def test_module_level_aiohttp_session_is_confirmed_kept_and_replayed_in_fresh_processes(
    monkeypatch, tmp_path
):
    """D24: an application holding a module-level aiohttp session fails on a second run in the
    same process, so reported search failures, kept bundles and replays run in fresh spawned
    processes."""
    from earful.livekit import explore, keep, replay

    monkeypatch.delenv("EARFUL_WORKERS", raising=False)
    narrow = {"variables": (), "faults": ("backend.error",), "words": False}

    # Healthy app: search does not falsely report A2/outside-backend from reused-process state.
    healthy = explore("twice.livekit_http_module_session:healthy_module_session", **narrow)
    assert healthy.predicates() == []

    # Broken app: real A3/rule failure is confirmed in a fresh process, kept, and replayed cleanly.
    broken = explore("twice.livekit_http_module_session:broken_module_session", **narrow)
    assert any(str(p) == "A3/rule" for p in broken.predicates())
    assert broken.runner.by_purpose.get("confirm", 0) >= 1

    kept = keep(broken, "A3/rule", tmp_path / "kept", repeats=2)
    again = replay(kept, repeats=2)
    assert again.reproduced and again.repeatable and again.identical
