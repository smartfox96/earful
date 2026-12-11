"""The HTTP routes a case declares, and the run's byte server that answers them."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import urllib.request
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from fnmatch import translate
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from ..core.ledger import json_value
from ..core.timebase import seconds

if TYPE_CHECKING:
    from .http_server import Server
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
        if "?" in route.url:
            raise ValueError(
                f"HttpRoute.url {route.url!r} must not include a '?query' string; "
                "match the path and inspect HttpRequest.query in response=/key= instead"
            )
        params = _PARAMETER.findall(route.url)
        if len(params) != len(set(params)):
            dups = sorted({p for p in params if params.count(p) > 1})
            raise ValueError(f"HttpRoute.url {route.url!r} repeats path parameter(s): {dups}")
        seconds("http.latency", route.latency)


_PARAMETER = re.compile(r"\{([a-zA-Z_][a-zA-Z_0-9]*)\}")


def _normalize_url(url: str, *, include_query: bool = False) -> str:
    """Lowercase scheme/host and strip default :80/:443 ports for route matching and keying."""
    if url.startswith("/"):
        if include_query:
            return url
        return urlsplit(url).path or "/"
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if (scheme == "http" and netloc.endswith(":80")) or (
        scheme == "https" and netloc.endswith(":443")
    ):
        netloc = netloc.rsplit(":", 1)[0]
    path = parts.path or ("/" if "*" not in netloc else "")
    query = parts.query if include_query else ""
    return parts._replace(
        scheme=scheme, netloc=netloc, path=path, query=query, fragment=""
    ).geturl()


def _pattern(url: str) -> re.Pattern[str]:
    # Compile each glob fragment independently so named parameters capture one path segment.
    parts = _PARAMETER.split(_normalize_url(url))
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


_CLIENTS = (("httpcore", "httpx"), ("httpcore2", "httpx2"))  # each transport and its client


@contextmanager
def virtual_http(routes: Sequence[HttpRoute], context: RunContext) -> Iterator[Server]:
    """Answer the run's HTTP with its byte server: every installed async client library runs
    whole and connects to it through its seam."""
    from . import patches
    from .env import PROXY_ENV_KEYS, is_proxy_env
    from .http_aiohttp import install_aiohttp
    from .http_httpcore import install_httpcore
    from .http_server import Server
    from .socket_guard import live_sockets_allowed

    server = Server(routes, context)
    orig_getproxies = urllib.request.getproxies

    def _getproxies() -> dict[str, str]:
        return orig_getproxies() if live_sockets_allowed() else {}

    with ExitStack() as stack:
        stack.callback(server.close)
        if context.virtual or routes:
            env_scope = stack.enter_context(patches.scope())
            proxy_keys = set(PROXY_ENV_KEYS) | {k for k in os.environ if is_proxy_env(k)}
            for key in proxy_keys:
                env_scope.delitem(os.environ, key)
            stack.enter_context(patches.attribute(urllib.request, "getproxies", _getproxies))
            if importlib.util.find_spec("aiohttp") is not None:
                install_aiohttp(stack, server)
            for transport, client in _CLIENTS:
                if importlib.util.find_spec(transport) and importlib.util.find_spec(client):
                    install_httpcore(stack, server, transport, client, sync=context.virtual)
        yield server
