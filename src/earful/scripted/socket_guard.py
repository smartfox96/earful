"""Guard synchronous network sockets while the virtual clock owns the process."""

from __future__ import annotations

import contextlib
import contextvars
import errno
import socket
from collections.abc import Callable, Iterator
from typing import Any

from ..core.errors import mark
from . import patches

_ALLOW_LIVE_SOCKETS = contextvars.ContextVar[bool]("allow_live_sockets", default=False)


@contextlib.contextmanager
def allow_live_sockets() -> Iterator[None]:
    token = _ALLOW_LIVE_SOCKETS.set(True)
    try:
        yield
    finally:
        _ALLOW_LIVE_SOCKETS.reset(token)


@contextlib.contextmanager
def sockets_guarded(on_violation: Callable[[str], None]) -> Iterator[None]:
    def check(sock: socket.socket, address: Any) -> None:
        if _ALLOW_LIVE_SOCKETS.get() or (
            hasattr(socket, "AF_UNIX") and sock.family == socket.AF_UNIX
        ):
            return
        target = (
            f"{address[0]}:{address[1]}"
            if isinstance(address, tuple) and len(address) >= 2
            else repr(address)
        )
        detail = f"synchronous socket connect to {target}"
        on_violation(detail)
        raise mark(
            OSError(
                errno.ENETUNREACH,
                f"{detail} blocked on the virtual clock; "
                "declare HttpRoute on Case or virtualize the service",
            ),
            "harness_limit",
        )

    connect, connect_ex, sendto = (
        socket.socket.connect,
        socket.socket.connect_ex,
        socket.socket.sendto,
    )

    def guarded_connect(sock: socket.socket, address: Any) -> None:
        check(sock, address)
        connect(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: Any) -> int:
        check(sock, address)
        return connect_ex(sock, address)

    def guarded_sendto(sock: socket.socket, data: Any, *args: Any) -> int:
        check(sock, args[-1])
        return sendto(sock, data, *args)

    with (
        patches.attribute(socket.socket, "connect", guarded_connect),
        patches.attribute(socket.socket, "connect_ex", guarded_connect_ex),
        patches.attribute(socket.socket, "sendto", guarded_sendto),
    ):
        yield
