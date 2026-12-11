"""Guard synchronous network sockets and DNS lookups while the virtual clock owns the process."""

from __future__ import annotations

import contextlib
import contextvars
import errno
import ipaddress
import socket
from collections.abc import Callable, Iterator
from typing import Any

from ..core.errors import mark
from . import patches
from .escape_hints import socket_escape

_ALLOW_LIVE_SOCKETS = contextvars.ContextVar[bool]("allow_live_sockets", default=False)


def live_sockets_allowed() -> bool:
    """Whether live outbound sockets are permitted in the current context (e.g. ``record``)."""
    return _ALLOW_LIVE_SOCKETS.get()


@contextlib.contextmanager
def allow_live_sockets() -> Iterator[None]:
    token = _ALLOW_LIVE_SOCKETS.set(True)
    try:
        yield
    finally:
        _ALLOW_LIVE_SOCKETS.reset(token)


def _is_local_or_ip(host: Any, *, loopback_only: bool = False) -> bool:
    if host is None or host == "" or host == b"":
        return not loopback_only
    text = host.decode("utf-8", errors="replace") if isinstance(host, bytes) else str(host)
    if text.lower() == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    return addr.is_loopback if loopback_only else True


@contextlib.contextmanager
def sockets_guarded(on_violation: Callable[[str], None]) -> Iterator[None]:
    def check(sock: socket.socket, address: Any) -> None:
        if _ALLOW_LIVE_SOCKETS.get():
            return
        target = (
            f"{address[0]}:{address[1]}"
            if isinstance(address, tuple) and len(address) >= 2
            else repr(address)
        )
        port = address[1] if isinstance(address, tuple) and len(address) >= 2 else None
        detail = socket_escape(f"synchronous socket connect to {target}", port)
        on_violation(detail)
        raise mark(
            OSError(
                errno.ENETUNREACH,
                detail,
            ),
            "harness_limit",
        )

    def check_dns(host: Any, port: Any = None, *, loopback_only: bool = False) -> None:
        if _ALLOW_LIVE_SOCKETS.get() or _is_local_or_ip(host, loopback_only=loopback_only):
            return
        detail = socket_escape(f"name lookup of {host}", port)
        on_violation(detail)
        raise mark(
            socket.gaierror(
                socket.EAI_NONAME,
                detail,
            ),
            "harness_limit",
        )

    connect, connect_ex, sendto = (
        socket.socket.connect,
        socket.socket.connect_ex,
        socket.socket.sendto,
    )
    orig_getaddrinfo = socket.getaddrinfo
    orig_gethostbyname = socket.gethostbyname
    orig_gethostbyname_ex = socket.gethostbyname_ex
    orig_gethostbyaddr = socket.gethostbyaddr

    def guarded_connect(sock: socket.socket, address: Any) -> None:
        check(sock, address)
        connect(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: Any) -> int:
        check(sock, address)
        return connect_ex(sock, address)

    def guarded_sendto(sock: socket.socket, data: Any, *args: Any) -> int:
        check(sock, args[-1])
        return sendto(sock, data, *args)

    def guarded_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        check_dns(host, port)
        return orig_getaddrinfo(host, port, *args, **kwargs)

    def guarded_gethostbyname(hostname: str) -> str:
        check_dns(hostname)
        return orig_gethostbyname(hostname)

    def guarded_gethostbyname_ex(hostname: str) -> tuple[str, list[str], list[str]]:
        check_dns(hostname)
        return orig_gethostbyname_ex(hostname)

    def guarded_gethostbyaddr(ip_address: str) -> tuple[str, list[str], list[str]]:
        check_dns(ip_address, loopback_only=True)
        return orig_gethostbyaddr(ip_address)

    with (
        patches.attribute(socket.socket, "connect", guarded_connect),
        patches.attribute(socket.socket, "connect_ex", guarded_connect_ex),
        patches.attribute(socket.socket, "sendto", guarded_sendto),
        patches.attribute(socket, "getaddrinfo", guarded_getaddrinfo),
        patches.attribute(socket, "gethostbyname", guarded_gethostbyname),
        patches.attribute(socket, "gethostbyname_ex", guarded_gethostbyname_ex),
        patches.attribute(socket, "gethostbyaddr", guarded_gethostbyaddr),
    ):
        yield
