"""The run's HTTP/1.1 byte server. A client library runs whole and writes bytes to a seam; each
connection here parses them, hands a whole request to the server at its last byte, and frames
the answer. The server answers the case's routes and does each declared fault as a server does
it (``core.case_rules.HTTP_FAULTS``)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, replace
from importlib import import_module
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from ..core import case_rules as rules
from ..core.backend import BackendError, Pending, current_tool
from ..core.timebase import to_seconds
from ..core.witnessing import witness
from .escape_hints import app_callsite, refused_proxy, unmatched_http, unmatched_websocket
from .http import HttpRequest, HttpRoute, _normalize_url, _pattern, _payload, _request, _response

if TYPE_CHECKING:
    from .kernel.context import RunContext

_BAD_REQUEST = b"HTTP/1.1 400 Bad Request\r\ncontent-length: 0\r\nconnection: close\r\n\r\n"
_UNFRAMED = b"HTTP/1.1 500 Internal Server Error\r\ncontent-length: 0\r\nconnection: close\r\n\r\n"
_NO_BODY = (204, 304)
_SECRET_QUERY_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "key",
        "token",
        "access_token",
        "auth",
        "secret",
        "password",
        "client_secret",
    }
)


def _redact_url(url: str) -> str:
    parts = urlsplit(url)
    if not parts.query:
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    changed = False
    redacted: list[tuple[str, str]] = []
    for k, v in pairs:
        if k.lower() in _SECRET_QUERY_KEYS:
            redacted.append((k, "[REDACTED]"))
            changed = True
        else:
            redacted.append((k, v))
    if not changed:
        return url
    return parts._replace(query=urlencode(redacted, safe="[]")).geturl()


class Wire(Protocol):
    """A seam's end of one connection: what the server sends, and how it ends it."""

    def to_client(self, data: bytes) -> None: ...

    def end(self, *, reset: bool) -> None: ...


@dataclass(frozen=True)
class Received:
    """A whole request as it reached the server."""

    method: str
    url: str
    headers: dict[str, str]
    body: bytes
    site: str | None = None
    raw_target: str = ""


class Connection:
    """One HTTP/1.1 connection: one request at a time, answered before the next is read."""

    def __init__(self, server: Server, wire: Wire, number: int, client: str) -> None:
        self._h11 = import_module("h11")
        self._state = self._h11.Connection(self._h11.SERVER)
        self._head: Any = None
        self._site: str | None = None
        self._body = bytearray()
        self.server, self.wire, self.number, self.client = server, wire, number, client
        self.scheme = "http"  # a seam sets "https" when the client starts TLS
        self.waiting: int | None = None  # the request read and not yet answered
        self.method = ""
        self.task: asyncio.Task[None] | None = None
        self.closed = False

    def receive(self, data: bytes) -> None:
        """What the client wrote. An empty write is not an end of file. The server's own
        failure answers 500 and is a harness error: it never reaches the client's write."""
        if self.closed or not data:
            return
        try:
            self._state.receive_data(data)
            self._pump()
        except Exception as exc:  # noqa: BLE001 - Earful's own failure, named in the run
            self.server.error(f"the HTTP server failed on request {self.waiting}: {exc!r}")
            self.wire.to_client(_UNFRAMED)
            self.close()

    def eof(self) -> None:
        """The client closed the connection."""
        if self.closed:
            return
        self._finish()
        if self.waiting is not None:
            self.server.client_closed(self.waiting)

    def start(self, work: Coroutine[Any, Any, None]) -> None:
        self.task = asyncio.get_running_loop().create_task(work)

    def answer(self, status: int, headers: dict[str, str], body: bytes) -> None:
        """Frame and send an answer; one the server cannot frame gives a 500 and an error."""
        if self.closed:
            return
        h11 = self._h11
        fields = dict(headers)
        no_body = (100 <= status < 200) or status in _NO_BODY
        if not no_body and not any(
            k.lower() in ("content-length", "transfer-encoding") for k in fields
        ):
            fields["Content-Length"] = str(len(body))
        try:
            framed = [(k.encode("ascii"), v.encode()) for k, v in fields.items()]
            data = self._state.send(h11.Response(status_code=status, headers=framed))
            if self.method != "HEAD" and not no_body and body:
                data += self._state.send(h11.Data(data=body))
            data += self._state.send(h11.EndOfMessage())
        except (h11.LocalProtocolError, UnicodeError, ValueError) as exc:
            self.server.error(f"the answer to request {self.waiting} cannot be framed: {exc}")
            self.wire.to_client(_UNFRAMED)
            self.close()
            return
        self.waiting = None
        self.wire.to_client(data)
        if self._state.our_state is h11.MUST_CLOSE:
            self.close()
        elif self._state.our_state is h11.DONE and self._state.their_state is h11.DONE:
            self._state.start_next_cycle()
            self.task = None
            self._pump()

    def close(self) -> None:
        """End the connection with an end of file."""
        if not self.closed:
            self._finish()
            self.wire.end(reset=False)

    def abort(self) -> None:
        """End the connection with a reset."""
        if not self.closed:
            self._finish()
            self.wire.end(reset=True)

    def _finish(self) -> None:
        self.closed = True
        self.server.open.discard(self)
        if self.task is not None and self.task is not asyncio.current_task():
            self.task.cancel()

    def _pump(self) -> None:
        h11 = self._h11
        while not self.closed:
            try:
                event = self._state.next_event()
            except h11.RemoteProtocolError as exc:
                self.server.error(f"a client sent bytes the server cannot read as HTTP: {exc}")
                self.wire.to_client(_BAD_REQUEST)
                self.close()
                return
            if event in (h11.NEED_DATA, h11.PAUSED) or isinstance(event, h11.ConnectionClosed):
                return
            if isinstance(event, h11.Request):
                self._head, self._body = event, bytearray()
                self._site = app_callsite()
                if self._state.they_are_waiting_for_100_continue:
                    continued = h11.InformationalResponse(status_code=100, headers=[])
                    self.wire.to_client(self._state.send(continued))
            elif isinstance(event, h11.Data):
                self._body += event.data
            elif isinstance(event, h11.EndOfMessage):
                self.server.received(self, self._received())

    def _received(self) -> Received:
        headers: dict[str, str] = {}
        for raw_name, raw_value in self._head.headers:
            name, value = raw_name.decode("ascii").lower(), raw_value.decode(errors="replace")
            headers[name] = f"{headers[name]}, {value}" if name in headers else value
        target = self._head.target.decode("ascii")
        self.method = self._head.method.decode("ascii")
        url = target  # absolute form, as to a proxy, or a CONNECT's authority
        if target.startswith("/"):
            url = f"{self.scheme}://{headers.get('host', '')}{target}"
        return Received(self.method, url, headers, bytes(self._body), self._site, target)


class Server:
    """The case's routes, answered as a server would, with the declared faults."""

    def __init__(self, routes: Sequence[HttpRoute], context: RunContext) -> None:
        self.routes = [(route, _pattern(route.url)) for route in routes]
        self.context = context
        self.resets = context.declared_faults("http.connection_reset")
        self.aborts = context.declared_faults("http.connection_aborted")
        self.refused = context.declared_faults("http.connection_refused")
        self.requests = 0  # the requests it accepted a connection for, matched to a route
        self.connections = 0  # the connection attempts the seams saw
        self.open: set[Connection] = set()
        self._cut: dict[tuple[str, str, bytes], list[tuple[int, int]]] = {}

    def error(self, message: str) -> str:
        if message not in self.context.errors:
            self.context.errors.append(message)
        return message

    def flush_pre_start(self) -> None:
        self.context.ledger.flush_pre_start()

    def close(self) -> None:
        """The run is over: every connection still open ends."""
        for connection in tuple(self.open):
            connection.close()

    def connect(self, wire: Wire, client: str) -> Connection | None:
        """A client's connection attempt; None when it is refused."""
        self.connections += 1
        if self.connections in self.refused:
            self._injected("http.connection_refused", self.connections, None)
            return None
        if importlib.util.find_spec("h11") is None:
            self.error("Earful's HTTP server reads requests with h11, which is not installed")
            return None
        connection = Connection(self, wire, self.connections, client)
        self.open.add(connection)
        return connection

    def received(self, connection: Connection, received: Received) -> None:
        """A whole request at its last byte, in the step in which the client wrote it."""
        if received.method.upper() == "CONNECT" or received.raw_target.startswith(
            ("http://", "https://")
        ):
            target = received.raw_target or received.url
            message = self.error(
                refused_proxy(f"HTTP proxy request {received.method} {target}", site=received.site)
            )
            connection.answer(
                407,
                {"Content-Type": "text/plain; charset=utf-8", "Connection": "close"},
                message.encode(),
            )
            return
        upgrades = [t.strip().lower() for t in received.headers.get("upgrade", "").split(",")]
        if "websocket" in upgrades:
            message = self.error(
                unmatched_websocket(received.url, tool=current_tool.get(), site=received.site)
            )
            connection.answer(
                426,
                {"Content-Type": "text/plain; charset=utf-8", "Connection": "close"},
                message.encode(),
            )
            return
        found = self._route(received)
        if found is None:
            message = self.error(
                unmatched_http(
                    received.method, received.url, tool=current_tool.get(), site=received.site
                )
            )
            connection.answer(404, {"Content-Type": "text/plain; charset=utf-8"}, message.encode())
            return
        route, request = found
        self.requests += 1
        nth = connection.waiting = self.requests
        self._http_requested(nth, route, request, connection)
        if nth in self.resets and self.resets[nth] is None:
            self._injected("http.connection_reset", nth, None)
            self._closed_on(nth, request)
            connection.waiting = None
            connection.close()
            return
        write: Pending | None = None
        if route.intent is not None:
            refusal = self._refusal()
            if refusal is not None:
                connection.answer(500, {"Content-Type": "text/plain"}, self.error(refusal).encode())
                return
            try:
                write = self._begin(route, request, nth)
            except Exception as exc:  # noqa: BLE001 - a route's own callable raised
                self._raised(connection, route, exc)
                return
        connection.start(self._respond(connection, nth, route, request, write))

    def client_closed(self, nth: int) -> None:
        self.context.ledger.append("backend", "http.client_closed", request=nth)

    def _route(self, received: Received) -> tuple[HttpRoute, HttpRequest] | None:
        request = _request(received.method, received.url, received.headers, received.body)
        target = _normalize_url(request.url)
        methods = (request.method, "GET") if request.method == "HEAD" else (request.method,)
        for method in methods:
            for route, pattern in self.routes:
                if route.method.upper() not in ("*", method):
                    continue
                match = pattern.fullmatch(request.path if route.url.startswith("/") else target)
                if match:
                    params = {k: unquote(v) for k, v in match.groupdict().items()}
                    return route, replace(request, path_params=params)
        return None

    def _refusal(self) -> str | None:
        backend = self.context.backend
        fault, duplicate = backend.upcoming()
        refused = rules.http_refusal("client.duplicate_write" if duplicate else fault or "")
        if refused is None:
            return None
        message = f"{refused} (backend write {backend.next_request})"
        backend.consume_refused()
        return message

    def _begin(self, route: HttpRoute, request: HttpRequest, nth: int) -> Pending:
        assert route.intent is not None
        key = None
        if route.key is not None:
            key = route.key(request)
        elif route.key_header is not None:
            key = request.headers.get(route.key_header.lower())
        idempotent = request.method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS", "TRACE")
        if key is None and idempotent:
            digest = hashlib.sha256(request.body).hexdigest()[:16]
            key = f"{request.method} {_normalize_url(request.url, include_query=True)} {digest}"
        payload = _payload(request) if route.payload is None else route.payload(request)
        return self.context.backend.begin(
            route.intent,
            payload,
            key=key,
            latency=route.latency,
            http=nth,
            idempotent=idempotent,
            at_read=nth in self.resets or nth in self.aborts,
        )

    async def _respond(
        self,
        connection: Connection,
        nth: int,
        route: HttpRoute,
        request: HttpRequest,
        write: Pending | None,
    ) -> None:
        try:
            if nth in self.resets or nth in self.aborts:
                await self._end_after(connection, nth, request)
            elif write is not None:
                await self._answer_write(connection, nth, route, request, write)
            else:
                if route.latency:
                    await asyncio.sleep(route.latency)
                body = route.response
                connection.answer(
                    *_response(route.status, body(request) if callable(body) else body)
                )
        except Exception as exc:  # noqa: BLE001 - a route that raises answers 500
            self._raised(connection, route, exc)

    async def _end_after(self, connection: Connection, nth: int, request: HttpRequest) -> None:
        aborted = nth in self.aborts
        us = self.aborts[nth] if aborted else self.resets[nth]
        assert us is not None
        await asyncio.sleep(to_seconds(us))
        self._injected("http.connection_aborted" if aborted else "http.connection_reset", nth, us)
        self._closed_on(nth, request)
        connection.waiting = None
        connection.abort() if aborted else connection.close()

    async def _answer_write(
        self,
        connection: Connection,
        nth: int,
        route: HttpRoute,
        request: HttpRequest,
        write: Pending,
    ) -> None:
        if write.fault == "backend.stall":
            await asyncio.get_running_loop().create_future()  # read, and never answered
        if write.fault == "backend.drop":
            assert write.give_up_us is not None
            await asyncio.sleep(to_seconds(write.give_up_us))
            self._closed_on(nth, request)
            connection.waiting = None
            connection.close()
            return
        error = {"error": "service unavailable"} if route.error_body is None else route.error_body
        try:
            receipt = await write.outcome
        except BackendError:
            connection.answer(*_response(route.error_status, error))
            return
        if write.fault == "backend.applied_then_error":
            connection.answer(*_response(route.error_status, error))
            return
        body = route.response
        if body is None:
            values = request.json_body if isinstance(request.json_body, dict) else {}
            body = {**values, "receipt": receipt}
        connection.answer(
            *_response(route.status, body(request, receipt) if callable(body) else body)
        )

    def _raised(self, connection: Connection, route: HttpRoute, exc: Exception) -> None:
        self.error(f"HTTP route {route.method} {route.url} raised {type(exc).__name__}: {exc}")
        connection.answer(500, {"Content-Type": "text/plain"}, b"the route raised")

    def _closed_on(self, nth: int, request: HttpRequest) -> None:
        """The server closed request ``nth`` without an answer: a same request in the same
        instant is the client library's retry."""
        self._cut.setdefault((request.method, request.url, request.body), []).append(
            (self.context.ledger.now_us(), nth)
        )

    def _injected(self, of: str, nth: int, us: int | None) -> None:
        self.context.ledger.append("world", "provider.fault_injected", of=of, nth=nth, us=us)

    @witness
    def _http_requested(
        self, nth: int, route: HttpRoute, request: HttpRequest, connection: Connection
    ) -> None:
        now = self.context.ledger.now_us()
        cut_key = (request.method, request.url, request.body)
        cuts = self._cut.get(cut_key)
        retry: dict[str, int] = {}
        while cuts and cuts[0][0] < now:
            cuts.pop(0)
        if cuts and cuts[0][0] == now:
            retry = {"retry_of": cuts.pop(0)[1]}
        if cuts is not None and not cuts:
            self._cut.pop(cut_key, None)
        self.context.ledger.append(
            "backend",
            "http.requested",
            request=nth,
            method=request.method,
            url=_redact_url(request.url),
            intent=route.intent,
            tool=current_tool.get(),
            client=connection.client,
            connection=connection.number,
            **retry,
        )


__all__ = ["Connection", "Received", "Server", "Wire"]
