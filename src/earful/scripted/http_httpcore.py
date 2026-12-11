"""The httpx and httpx2 seam: httpcore's network backend (and httpcore2's) connects every TCP
connection to the run's byte server over an in-memory stream, so the whole client runs above
it: its timeouts, cookies, redirects, retries and connection pool."""

from __future__ import annotations

import asyncio
import errno
from contextlib import ExitStack
from importlib import import_module
from typing import Any

from . import patches
from .escape_hints import sync_http
from .http_server import Connection, Server
from .socket_guard import live_sockets_allowed

_REFUSED = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
_RESET = ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")


def _stream_class(core: Any) -> type:
    """An ``AsyncNetworkStream`` of ``core`` (httpcore or httpcore2) over one connection."""

    class MemoryStream(core.AsyncNetworkStream):  # type: ignore[misc]
        def __init__(self) -> None:
            self.connection: Connection | None = None
            self._buffer = bytearray()
            self._ended: bool | None = None  # set when the server ends it: True for a reset
            self._closed = False
            self._ready = asyncio.Event()

        def attach(self, connection: Connection) -> None:
            self.connection = connection

        async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
            if not self._buffer and self._ended is None and not self._closed:
                self._ready.clear()
                try:
                    await asyncio.wait_for(self._ready.wait(), timeout)
                except asyncio.TimeoutError:
                    raise core.ReadTimeout(f"no data within {timeout} s") from None
            if not self._buffer and self._ended:
                raise core.ReadError(str(_RESET))
            data = bytes(self._buffer[:max_bytes])
            del self._buffer[:max_bytes]
            return data

        async def write(self, buffer: bytes, timeout: float | None = None) -> None:
            if self._ended is not None or self._closed:
                raise core.WriteError("the server closed the connection")
            assert self.connection is not None
            self.connection.receive(bytes(buffer))

        async def aclose(self) -> None:
            if not self._closed:
                self._closed = True
                self._ready.set()
                if self._ended is None and self.connection is not None:
                    self.connection.eof()

        async def start_tls(
            self, ssl_context: Any, server_hostname: str | None = None, timeout: Any = None
        ) -> Any:
            assert self.connection is not None
            self.connection.scheme = "https"
            return self

        def get_extra_info(self, info: str) -> Any:
            if info == "is_readable":
                return self._ended is not None or bool(self._buffer)
            return None

        def to_client(self, data: bytes) -> None:
            self._buffer += data
            self._ready.set()

        def end(self, *, reset: bool) -> None:
            self._ended = reset
            if reset:
                self._buffer.clear()
            self._ready.set()

    return MemoryStream


def install_httpcore(
    stack: ExitStack, server: Server, transport: str, client: str, *, sync: bool
) -> None:
    """Connect ``transport``'s TCP connections to ``server`` for the run and refuse Unix
    sockets by name. On the virtual clock a synchronous client is refused before it looks up
    a name: it would block the loop."""
    core = import_module(transport)
    mod = import_module(client)
    auto = getattr(import_module(f"{transport}._backends.auto"), "AutoBackend", None)
    if auto is None or not hasattr(auto, "connect_tcp"):
        raise ImportError(f"{transport} {core.__version__} has no _backends.auto.AutoBackend")
    stream_class = _stream_class(core)
    label = f"{client} {mod.__version__}"

    async def connect_tcp(self: Any, host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        stream = stream_class()
        connection = server.connect(stream, label)
        if connection is None:
            raise core.ConnectError(str(_REFUSED))
        stream.attach(connection)
        return stream

    async def connect_unix_socket(self: Any, path: str, *args: Any, **kwargs: Any) -> Any:
        raise core.ConnectError(
            server.error(f"{client} uds={path!r} is refused: Earful answers HTTP over TCP")
        )

    orig_sync_send = mod.Client._send_single_request

    def refuse_sync(_client: Any, request: Any) -> Any:
        if live_sockets_allowed():
            return orig_sync_send(_client, request)
        detail = f"synchronous {client}.Client cannot run on the virtual clock"
        message = server.error(sync_http(detail, client, request.method, str(request.url)))
        raise mod.ConnectError(message, request=request)

    stack.enter_context(patches.attribute(auto, "connect_tcp", connect_tcp))
    stack.enter_context(patches.attribute(auto, "connect_unix_socket", connect_unix_socket))
    if sync:
        stack.enter_context(patches.attribute(mod.Client, "_send_single_request", refuse_sync))


__all__ = ["install_httpcore"]
