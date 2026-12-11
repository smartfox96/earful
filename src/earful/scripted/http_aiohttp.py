"""The aiohttp seam: every connection aiohttp's TCP connector opens is made to the run's byte
server over an in-memory transport, so the whole client runs above it: its parser, timers,
cookies, redirects, retries and connection pool."""

from __future__ import annotations

import asyncio
import errno
from contextlib import ExitStack
from importlib import import_module
from typing import Any

from . import patches
from .clock import VIRTUAL_READS
from .escape_hints import refused_proxy
from .http_server import Connection, Server

_SEGMENT = 2**16  # the most one data_received call hands the client, as a socket read does
_REFUSED = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
_RESET = ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")
# What the seam relies on in aiohttp: a release without one of them is refused by name.
_NEEDED = (
    ("aiohttp.connector", "TCPConnector._create_connection"),
    ("aiohttp.connector", "monotonic"),
    ("aiohttp.connector", "UnixConnector._create_connection"),
    ("aiohttp.connector", "NamedPipeConnector._create_connection"),
    ("aiohttp.client_proto", "ResponseHandler"),
)


class _Transport(asyncio.Transport):
    """One in-memory connection: the client's writes go to the server's connection, and what
    the server sends reaches aiohttp's protocol a step later, as from a socket."""

    def __init__(self, loop: asyncio.AbstractEventLoop, peer: tuple[str, int]) -> None:
        super().__init__()
        self._loop, self._peer = loop, peer
        self._protocol: Any = None
        self.connection: Connection | None = None
        self._closing = False
        self._ending: bool | None = None  # set when the server ends it: True for a reset
        self._paused = False
        self._pending = bytearray()
        self._scheduled = False

    def attach(self, protocol: Any, connection: Connection) -> None:
        self._protocol, self.connection = protocol, connection

    def write(self, data: Any) -> None:
        if not self._closing and self.connection is not None:
            self.connection.receive(bytes(data))

    def writelines(self, list_of_data: Any) -> None:
        self.write(b"".join(bytes(piece) for piece in list_of_data))

    def is_closing(self) -> bool:
        return self._closing

    def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self.connection is not None:
            self.connection.eof()
        self._loop.call_soon(self._protocol.connection_lost, None)

    def abort(self) -> None:
        self.close()

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return {"peername": self._peer, "sockname": ("127.0.0.1", 0)}.get(name, default)

    def pause_reading(self) -> None:
        self._paused = True

    def resume_reading(self) -> None:
        self._paused = False
        self._schedule()

    def is_reading(self) -> bool:
        return not self._paused

    def get_write_buffer_size(self) -> int:
        return 0

    def set_write_buffer_limits(self, high: int | None = None, low: int | None = None) -> None:
        return None

    def can_write_eof(self) -> bool:
        return False

    def to_client(self, data: bytes) -> None:
        self._pending += data
        self._schedule()

    def end(self, *, reset: bool) -> None:
        """The server ends the connection: after what it sent, or at once with a reset."""
        self._ending = reset
        if reset:
            self._pending.clear()
        self._schedule()

    def _schedule(self) -> None:
        if not self._scheduled:
            self._scheduled = True
            self._loop.call_soon(self._flush)

    def _flush(self) -> None:
        self._scheduled = False
        if self._closing or self._paused:
            return
        if self._pending:
            piece = bytes(self._pending[:_SEGMENT])
            del self._pending[:_SEGMENT]
            self._protocol.data_received(piece)
            if self._pending or self._ending is not None:
                self._schedule()
        elif self._ending is not None:
            self._closing = True
            if self._ending:
                self._protocol.connection_lost(_RESET)
            else:
                self._protocol.eof_received()
                self._protocol.connection_lost(None)


def _check_seam() -> None:
    for module, name in _NEEDED:
        owner: Any = import_module(module)
        for part in name.split("."):
            if not hasattr(owner, part):
                version = import_module("aiohttp").__version__
                raise ImportError(f"aiohttp {version} has no {module}.{name}, Earful's HTTP seam")
            owner = getattr(owner, part)


def install_aiohttp(stack: ExitStack, server: Server) -> None:
    """Connect aiohttp's TCP connections to ``server`` for the run; refuse Unix sockets and
    named pipes by name; read aiohttp's keep-alive clock on the virtual clock."""
    _check_seam()
    aiohttp = import_module("aiohttp")
    connector = import_module("aiohttp.connector")
    client = f"aiohttp {aiohttp.__version__}"

    async def connect(self: Any, req: Any, traces: Any, timeout: Any) -> Any:
        proxy = getattr(req, "proxy", None)
        if proxy is not None:
            message = server.error(refused_proxy(f"aiohttp proxy {proxy} for {req.url}"))
            raise aiohttp.ClientConnectorError(req.connection_key, OSError(errno.EPERM, message))
        wire = _Transport(self._loop, (req.host, req.port))
        connection = server.connect(wire, client)
        if connection is None:
            raise aiohttp.ClientConnectorError(req.connection_key, _REFUSED)
        connection.scheme = "https" if req.is_ssl() else "http"
        protocol = self._factory()
        wire.attach(protocol, connection)
        protocol.connection_made(wire)
        return protocol

    async def refuse(self: Any, req: Any, traces: Any, timeout: Any) -> Any:
        kind = type(self).__name__
        message = server.error(
            f"aiohttp {kind} to {req.url} is refused: Earful answers HTTP over TCP connections"
        )
        raise aiohttp.ClientConnectorError(req.connection_key, OSError(errno.EPERM, message))

    stack.enter_context(patches.attribute(connector.TCPConnector, "_create_connection", connect))
    for kind in (connector.UnixConnector, connector.NamedPipeConnector):
        stack.enter_context(patches.attribute(kind, "_create_connection", refuse))
    stack.enter_context(patches.attribute(connector, "monotonic", VIRTUAL_READS["monotonic"]))


__all__ = ["install_aiohttp"]
