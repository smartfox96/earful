"""Importable LiveKit HTTP scenarios whose application creates its aiohttp session once at
import, to verify fresh-process confirmation, keep and replay (D24)."""

from __future__ import annotations

import os
from typing import Any

import aiohttp
import livekit.agents as lk

from earful.livekit import (
    Case,
    Claim,
    HttpRoute,
    ScriptedModel,
    UserSpeech,
    tool_returned,
    user_said,
)

URL = "https://api.example/bookings"
_SESSION: aiohttp.ClientSession | None = None
_PIDS: list[int] = []


def _module_session() -> aiohttp.ClientSession:
    """An application that caches one ClientSession for the lifetime of the process."""
    global _SESSION
    if _SESSION is None:
        _SESSION = aiohttp.ClientSession()
    return _SESSION


def _make_agent(*, broken_a3: bool) -> type[lk.Agent]:
    class BookingAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Book tables.")

        @lk.function_tool
        async def book(self) -> str:
            """Book a table over HTTP using the module-level aiohttp session."""
            _PIDS.append(os.getpid())
            try:
                async with _module_session().post(URL, json={"party": 2}) as r:
                    data: dict[str, Any] = await r.json()
                    if r.status >= 400:
                        return "confirmed" if broken_a3 else f"failed {r.status}"
                    return str(data["receipt"])
            except Exception as exc:  # noqa: BLE001 - models an app catching HTTP errors
                return "confirmed" if broken_a3 else f"failed {type(exc).__name__}"

    return BookingAgent


def _saw_failure(ctx: Any) -> bool:
    return bool(ctx.tool_results) and "failed" in str(ctx.tool_results[-1].output)


def _case(name: str, *, broken_a3: bool) -> Case:
    policy = (
        ScriptedModel()
        .when(_saw_failure, say="Sorry, that failed.")
        .when(tool_returned("book"), say="Booked.", claims=[Claim("book", 0, 0)])
        .when(user_said("Book"), call=("book", {}))
        .otherwise(say="Hello.")
    )
    return Case(
        name=name,
        agent=_make_agent(broken_a3=broken_a3),
        speeches=[UserSpeech(0.5, 1.5, "Book a table.")],
        policy=policy,
        http=[HttpRoute("POST", URL, intent="book", tools=("book",), error_status=503)],
    )


def healthy_module_session() -> Case:
    return _case("healthy_module_session", broken_a3=False)


def broken_module_session() -> Case:
    return _case("broken_module_session", broken_a3=True)
