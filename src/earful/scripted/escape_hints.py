"""Describe work the virtual clock cannot schedule and how to model it."""

from __future__ import annotations

import json
import socket
import sys
import sysconfig
import threading
from contextlib import suppress
from pathlib import Path
from types import FrameType
from typing import Any
from urllib.parse import urlsplit

PACKAGE = Path(__file__).resolve().parents[1]
_STDLIB = frozenset(Path(sysconfig.get_path(name)).resolve() for name in ("stdlib", "platstdlib"))
_PACKAGES = frozenset(Path(sysconfig.get_path(name)).resolve() for name in ("purelib", "platlib"))
_TELEMETRY_HOSTS = ("langfuse", "otel", "sentry", "posthog", "datadog", "segment")
_TELEMETRY_PATHS = ("/v1/traces", "/api/public/ingestion")
_WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
_EFFECT = 'effects={"tool": Effect("intent", target="myapp.services:Client.write")}'


def _installed(path: Path) -> bool:
    return (
        "site-packages" in path.parts
        or "dist-packages" in path.parts
        or any(path.is_relative_to(home) for home in _PACKAGES)
    )


def is_application_path(path: Path) -> bool:
    return not (
        path.is_relative_to(PACKAGE)
        or _installed(path)
        or any(path.is_relative_to(home) for home in _STDLIB)
    )


def app_callsite() -> str | None:
    """Find the nearest application frame or name the SDK when it owns the task."""
    frame: FrameType | None = sys._getframe(1)
    sdk = ""
    while frame is not None:
        filename = frame.f_code.co_filename
        if not filename.startswith("<"):
            path = Path(filename).resolve()
            if is_application_path(path):
                return f"{path.name}:{frame.f_lineno} in {frame.f_code.co_name}"
            if not sdk and _installed(path):
                sdk = frame.f_globals.get("__name__", "").partition(".")[0]
        frame = frame.f_back
    return f"via {sdk}" if sdk else None


def _location(site: str | None = None) -> str:
    where = site or app_callsite()
    return f" ({where})" if where else ""


def _hint(message: str, lines: tuple[str, str, str], *, site: str | None = None) -> str:
    return f"{message}{_location(site)}\n" + "\n".join(f"  {line}" for line in lines)


def _http_target(url: str) -> tuple[str, str, bool]:
    address = urlsplit(url)
    host = address.netloc.rsplit("@", 1)[-1]
    root = f"{address.scheme}://{host}"
    telemetry = any(name in host.lower() for name in _TELEMETRY_HOSTS) or address.path.startswith(
        _TELEMETRY_PATHS
    )
    return root, f"{root}{address.path or '/'}", telemetry


def _http_route(method: str, url: str, *, write: bool) -> str:
    root, target, telemetry = _http_target(url)
    if telemetry:
        return f'http=[HttpRoute("*", {json.dumps(root + "/*")}, response={{}})]'
    if not write:
        if method in _WRITE_METHODS:
            return (
                f"http=[HttpRoute({json.dumps(method)}, {json.dumps(target)}, "
                'response={"ok": True})]'
            )
        return f'http=[HttpRoute("*", {json.dumps(root + "/*")}, response={{}})]'
    return (
        f"http=[HttpRoute({json.dumps(method)}, {json.dumps(target)}, "
        'intent="intent", response={"ok": True})]'
    )


def unmatched_http(method: str, url: str, *, tool: int | None, site: str | None) -> str:
    _, target, _ = _http_target(url)
    caller = f" from tool invocation {tool}" if tool is not None else ""
    return _hint(
        f"unmatched HTTP request {method} {target}{caller}",
        (
            "# Pass this route to Case. Use an intent for a durable write.",
            _http_route(method, url, write=tool is not None and method not in ("GET", "HEAD")),
            f"# For a non-HTTP helper, pass {_EFFECT} to Case.",
        ),
        site=site,
    )


def unmatched_websocket(url: str, *, tool: int | None, site: str | None) -> str:
    _, target, _ = _http_target(url)
    caller = f" from tool invocation {tool}" if tool is not None else ""
    return _hint(
        f"WebSocket upgrade to {target}{caller} is not answered by HttpRoute",
        (
            "# HttpRoute serves HTTP/1.1 request-response pairs, not WebSocket streams.",
            f"# Stand in for the WebSocket client helper with {_EFFECT},",
            "# or inject an in-memory fake for the streaming dependency.",
        ),
        site=site,
    )


def refused_proxy(detail: str, *, site: str | None = None) -> str:
    return _hint(
        f"{detail}; Earful answers target hosts directly without an HTTP proxy",
        (
            "# Remove explicit proxy configuration and declare HttpRoute for the target host:",
            'http=[HttpRoute("*", "https://api.example/*", response={})]',
            f"# Or stand in for the service helper with {_EFFECT}.",
        ),
        site=site,
    )


def sync_http(message: str, client: str, method: str, url: str) -> str:
    _, target, _ = _http_target(url)
    return _hint(
        f"{message} ({method} {target})",
        (
            f"# use {client}.AsyncClient and await the request, then pass this route to Case.",
            _http_route(method, url, write=False),
            '# For a blocking tool write, pass effects={"tool": Effect("intent")} to Case.',
        ),
    )


def socket_escape(detail: str, port: object = None) -> str:
    service = (
        {443: "HTTPS", 6379: "Redis", 5432: "Postgres"}.get(port) if isinstance(port, int) else None
    )
    target = f"{detail} ({service})" if service else detail
    return _hint(
        f"{target} blocked on the virtual clock",
        (
            "# For async HTTP, declare HttpRoute on Case and use an async client.",
            _EFFECT,
            "# Pass the effect to Case, or disable the SDK's telemetry for this run.",
        ),
    )


def thread_escape(name: str, target: Any, *, daemon: bool | None) -> str:
    what = getattr(target, "__qualname__", None) or type(target).__qualname__
    return _hint(
        f"thread {name!r} runs {what} (daemon={daemon})",
        (
            "# For a passive SDK or telemetry daemon only:",
            "Case(..., allow_daemon_threads=True)",
            f"# Otherwise virtualize its dependency with {_EFFECT}.",
        ),
    )


def descriptor_escape(fd: Any, callback: Any) -> str:
    peer = local = None
    with suppress(OSError, ValueError, AttributeError):
        sock = socket.socket(fileno=fd if isinstance(fd, int) else fd.fileno())
        try:
            with suppress(OSError):
                peer = sock.getpeername()
            local = sock.getsockname()
        finally:
            sock.detach()
    endpoint = peer or local
    action = f"socket {'peer' if peer else 'bound at'} {endpoint!r}" if endpoint else "descriptor"
    callback_name = getattr(callback, "__qualname__", type(callback).__qualname__)
    return _hint(
        f"loop watched a {action} for {callback_name}",
        (
            "# Pass this effect to Case to stand in for the real connection:",
            _EFFECT,
            "# Use an in-memory fake when the service has no durable write.",
        ),
    )


class EscapeLog:
    """Count real-time work and keep any details the guard captured."""

    def __init__(self, kinds: tuple[str, ...]) -> None:
        self._counts = dict.fromkeys(kinds, 0)
        self._details: dict[str, None] = {}
        self._lock = threading.Lock()

    def add(self, kind: str | None, detail: str | None = None) -> None:
        with self._lock:
            if kind is not None:
                self._counts[kind] = self._counts.get(kind, 0) + 1
            if detail is not None:
                self._details[detail] = None

    def lines(self) -> list[str]:
        with self._lock:
            counts = ", ".join(f"{kind}: {n}" for kind, n in self._counts.items() if n)
            summaries = [f"work left the virtual clock ({counts})"] if counts else []
            return summaries + [f"work left the virtual clock: {line}" for line in self._details]
