"""Route application HTTP calls through the scripted backend."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from fnmatch import translate
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from ..core.backend import BackendError, BackendTimeout, current_tool
from ..core.ledger import json_value
from ..core.timebase import seconds, to_seconds

if TYPE_CHECKING:
    from .kernel.context import RunContext


@dataclass(frozen=True)
class HttpRequest:
    """The request as seen by an HTTP route."""

    method: str
    url: str
    path: str
    query: dict[str, tuple[str, ...]]
    headers: dict[str, str]
    body: bytes
    json_body: Any
    path_params: dict[str, str]


@dataclass(frozen=True)
class HttpRoute:
    """Match a URL or path and script a response or a durable write."""

    method: str
    url: str
    intent: str | None = None
    tools: tuple[str, ...] = ()
    key_header: str | None = "Idempotency-Key"
    key: Callable[[HttpRequest], str | None] | None = None
    payload: Callable[[HttpRequest], dict[str, Any]] | None = None
    response: Any = None
    status: int = 200
    error_status: int = 503
    error_body: Any = None
    latency: float = 0.0


def check_http_routes(routes: Sequence[HttpRoute]) -> None:
    for route in routes:
        if not isinstance(route, HttpRoute):
            raise ValueError("http routes must be HttpRoute instances")  # noqa: TRY004
        if any(not isinstance(v, str) or not v.strip() for v in (route.method, route.url)):
            raise ValueError("an HttpRoute needs a nonempty method and URL")
        if route.intent is not None and (not isinstance(route.intent, str) or not route.intent):
            raise ValueError("an HTTP write needs a nonempty intent")
        if (
            isinstance(route.tools, str)
            or not isinstance(route.tools, Sequence)
            or not all(isinstance(name, str) for name in route.tools)
        ):
            raise ValueError("HTTP route tools must be a sequence of tool names")
        if any(
            type(code) is not int or not 100 <= code <= 599
            for code in (route.status, route.error_status)
        ):
            raise ValueError("HTTP route status and error_status must be integers from 100 to 599")
        seconds("http.latency", route.latency)


_PARAMETER = re.compile(r"\{([a-zA-Z_][a-zA-Z_0-9]*)\}")


def _pattern(url: str) -> re.Pattern[str]:
    # Compile each glob fragment independently so named parameters capture one path segment.
    parts = _PARAMETER.split(url)
    return re.compile(
        "".join(
            f"(?P<{part}>[^/]+)"
            if i % 2
            else translate(part).removesuffix(r"\Z").removesuffix(r"\z")
            for i, part in enumerate(parts)
        )
    )


def _request(method: str, url: str, headers: Any, body: bytes) -> HttpRequest:
    address = urlsplit(url)
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeError):
        parsed = None
    return HttpRequest(
        method.upper(),
        url,
        address.path or "/",
        {
            name: tuple(values)
            for name, values in parse_qs(address.query, keep_blank_values=True).items()
        },
        {str(name).lower(): str(value) for name, value in headers.items()},
        body,
        parsed,
        {},
    )


def _payload(req: HttpRequest) -> dict[str, Any]:
    value = json_value(req.json_body)
    if isinstance(value, dict):
        return {**req.path_params, **value}
    if value is not None or req.body.strip() == b"null":
        return {**req.path_params, "body": value}
    return dict(req.path_params)


def _response(status: int, body: Any) -> tuple[int, dict[str, str], bytes]:
    headers: dict[str, str] = {}
    if isinstance(body, tuple) and len(body) == 3 and isinstance(body[0], int):
        status, headers, body = body
        headers = dict(headers)
    if isinstance(body, bytes):
        return status, headers, body
    if isinstance(body, str):
        return status, headers, body.encode()
    if not any(name.lower() == "content-type" for name in headers):
        headers["Content-Type"] = "application/json"
    return status, headers, json.dumps(body, allow_nan=False).encode()


class _Unmatched(Exception):
    pass


class _Reset(Exception):
    pass


class _Http:
    def __init__(self, routes: Sequence[HttpRoute], context: RunContext) -> None:
        self.routes = [(route, _pattern(route.url)) for route in routes]
        self.context = context
        self.resets = context.declared_faults("http.connection_reset")
        self.nth = 0
        self.writes: set[asyncio.Task[None]] = set()

    def error(self, message: str) -> str:
        if message not in self.context.errors:
            self.context.errors.append(message)
        return message

    def flush_pre_start(self) -> None:
        self.context.ledger.flush_pre_start()

    async def settle(self) -> None:
        if self.writes:
            await asyncio.wait(self.writes)
            for task in tuple(self.writes):
                if task.done():
                    self.writes.remove(task)
                    task.result()

    def close(self) -> None:
        for task in self.writes:
            if task.done() and not task.cancelled():
                task.result()
            else:
                task.cancel()
        self.writes.clear()

    async def dispatch(self, req: HttpRequest) -> tuple[int, dict[str, str], bytes]:
        address = urlsplit(req.url)
        target = address._replace(path=req.path, query="", fragment="").geturl()
        for route, pattern in self.routes:
            if route.method.upper() not in ("*", req.method):
                continue
            match = pattern.fullmatch(req.path if route.url.startswith("/") else target)
            if match:
                return await self._matched(
                    route,
                    replace(req, path_params={k: unquote(v) for k, v in match.groupdict().items()}),
                )
        raise _Unmatched(
            self.error(
                f"unmatched HTTP request {req.method} {req.url}; "
                "declare an HttpRoute in Case(http=[...]) or an Effect in Case(effects={...})"
            )
        )

    async def _matched(
        self, route: HttpRoute, req: HttpRequest
    ) -> tuple[int, dict[str, str], bytes]:
        self.nth += 1
        nth, ledger = self.nth, self.context.ledger
        ledger.append(
            "backend",
            "http.requested",
            request=nth,
            method=req.method,
            url=req.url,
            intent=route.intent,
            tool=current_tool.get(),
        )
        if nth in self.resets:
            us = self.resets[nth]
            if route.intent is not None and us is not None:
                self.writes.add(
                    asyncio.create_task(
                        self._detached(route, req, max(route.latency, to_seconds(us + 100_000)))
                    )
                )
            await asyncio.sleep(to_seconds(us or 0))
            ledger.append(
                "world", "provider.fault_injected", of="http.connection_reset", nth=nth, us=us
            )
            raise _Reset(f"connection reset for {req.method} {req.url}")
        body = route.response
        if route.intent is None:
            if route.latency:
                await asyncio.sleep(route.latency)
            return _response(route.status, body(req) if callable(body) else body)
        try:
            receipt = await self._write(route, req, route.latency)
        except BackendError:
            error = (
                {"error": "service unavailable"} if route.error_body is None else route.error_body
            )
            return _response(route.error_status, error)
        if body is None:
            values = req.json_body if isinstance(req.json_body, dict) else {}
            body = {"receipt": receipt, **values}
        return _response(route.status, body(req, receipt) if callable(body) else body)

    async def _write(self, route: HttpRoute, req: HttpRequest, latency: float) -> str:
        assert route.intent is not None
        key = None
        if route.key is not None:
            key = route.key(req)
        elif route.key_header is not None:
            key = req.headers.get(route.key_header.lower())
        payload = _payload(req) if route.payload is None else route.payload(req)
        return await self.context.backend.write(route.intent, payload, key=key, latency=latency)

    async def _detached(self, route: HttpRoute, req: HttpRequest, latency: float) -> None:
        try:
            await self._write(route, req, latency)
        except (BackendError, BackendTimeout):
            pass


def _patch_httpx(stack: ExitStack, http: _Http, mod: Any) -> None:
    async def handle(req: Any) -> Any:
        try:
            status, headers, body = await http.dispatch(
                _request(req.method, str(req.url), req.headers, req.content)
            )
        except BackendTimeout as exc:
            raise mod.ReadTimeout(str(exc), request=req) from exc
        except _Unmatched as exc:
            raise mod.ConnectError(str(exc), request=req) from exc
        except _Reset as exc:
            raise mod.RemoteProtocolError(str(exc), request=req) from exc
        return mod.Response(status, headers=headers, content=body, request=req)

    def sync(_client: Any, req: Any) -> Any:
        message = http.error(
            f"synchronous httpx.Client cannot run on the virtual clock ({req.method} {req.url}); "
            "use httpx.AsyncClient"
        )
        raise mod.ConnectError(message, request=req)

    transport = mod.MockTransport(handle)
    stack.enter_context(
        patch.object(mod.AsyncClient, "_transport_for_url", lambda _c, _u: transport)
    )
    if http.context.virtual:
        stack.enter_context(patch.object(mod.Client, "_send_single_request", sync))


@contextmanager
def virtual_http(routes: Sequence[HttpRoute], context: RunContext) -> Iterator[_Http]:
    """Intercept installed async HTTP clients for the duration of a scripted run."""
    from importlib import import_module

    http = _Http(routes, context)
    with ExitStack() as stack:
        stack.callback(http.close)
        if context.virtual or routes:
            if importlib.util.find_spec("httpx") is not None:
                _patch_httpx(stack, http, import_module("httpx"))
            if importlib.util.find_spec("aiohttp") is not None:
                from .http_aiohttp import patch_aiohttp

                patch_aiohttp(stack, http, import_module("aiohttp"))
        yield http
