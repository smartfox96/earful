"""The in-memory response returned by the aiohttp interception seam."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import ExitStack
from http import HTTPStatus
from importlib import import_module
from typing import Any
from unittest.mock import patch
from urllib.parse import urlencode

from ..core.backend import BackendTimeout
from .http import _Http, _request, _Reset, _Unmatched


class _AioStream:
    """Read the virtual response body with an independent stream cursor."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self._offset = 0

    async def read(self, n: int = -1) -> bytes:
        end = len(self._body) if n < 0 else min(self._offset + n, len(self._body))
        data = self._body[self._offset : end]
        self._offset = end
        return data

    async def readany(self) -> bytes:
        return await self.read()

    async def readline(self) -> bytes:
        newline = self._body.find(b"\n", self._offset)
        return await self.read(-1 if newline < 0 else newline + 1 - self._offset)

    async def iter_chunked(self, n: int) -> AsyncIterator[bytes]:
        if n <= 0:
            raise ValueError("HTTP response chunk size must be positive")
        while chunk := await self.read(n):
            yield chunk

    async def iter_any(self) -> AsyncIterator[bytes]:
        if chunk := await self.readany():
            yield chunk

    def at_eof(self) -> bool:
        return self._offset == len(self._body)

    def __aiter__(self) -> _AioStream:
        return self

    async def __anext__(self) -> bytes:
        if line := await self.readline():
            return line
        raise StopAsyncIteration


class AioResponse:
    def __init__(self, library: Any, request_info: Any, status: int, headers: Any, body: bytes):
        self._library = library
        self._body = body
        self.content = _AioStream(body)
        self.request_info = request_info
        self.method = request_info.method
        self.url = request_info.url
        self.real_url = request_info.real_url
        self.status = status
        self.reason = ""
        try:
            self.reason = HTTPStatus(status).phrase
        except ValueError:
            pass
        self.headers = headers
        self.history: tuple[Any, ...] = ()
        self.closed = False

    @property
    def ok(self) -> bool:
        return self.status < 400

    def raise_for_status(self) -> None:
        if not self.ok:
            raise self._library.ClientResponseError(
                self.request_info,
                self.history,
                status=self.status,
                message=self.reason,
                headers=self.headers,
            )

    async def read(self) -> bytes:
        return self._body

    async def text(self, encoding: str | None = None, errors: str = "strict") -> str:
        return self._body.decode(encoding or "utf-8", errors=errors)

    async def json(
        self,
        *,
        encoding: str | None = None,
        loads: Any = json.loads,
        content_type: str | None = "application/json",
    ) -> Any:
        actual = self.headers.get("Content-Type", "").partition(";")[0].lower().strip()
        if content_type and not (
            actual == content_type
            or (content_type == "application/json" and actual.endswith("+json"))
        ):
            raise self._library.ContentTypeError(
                self.request_info,
                self.history,
                status=self.status,
                message=f"Attempt to decode JSON with unexpected mimetype: {actual}",
                headers=self.headers,
            )
        text = await self.text(encoding)
        return loads(text) if text.strip() else None

    def release(self) -> None:
        self.closed = True

    close = release

    async def wait_for_close(self) -> None:
        self.release()

    async def __aenter__(self) -> AioResponse:  # noqa: PYI034 - Self requires Python 3.11
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.release()


def _chunk_bytes(chunk: Any) -> bytes:
    return chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk)


async def _read_request_body(data: Any) -> bytes:
    if data is None:
        return b""
    if isinstance(data, (bytes, bytearray, memoryview, str)):
        return _chunk_bytes(data)
    if hasattr(data, "__aiter__"):
        return b"".join([_chunk_bytes(chunk) async for chunk in data])
    if hasattr(data, "read"):
        return _chunk_bytes(data.read())
    return b"".join(_chunk_bytes(chunk) for chunk in data)


def patch_aiohttp(stack: ExitStack, http: _Http, mod: Any) -> None:
    multidict = import_module("multidict")

    async def handle(session: Any, method: str, url: Any, **kw: Any) -> Any:
        if session.closed:
            raise RuntimeError("Session is closed")
        address = session._build_url(url)
        if kw.get("params"):
            address = address.extend_query(kw["params"])
        headers = session._prepare_headers(kw.get("headers"))
        data = kw.get("data")
        if kw.get("json") is not None:
            if data is not None:
                raise ValueError("data and json parameters cannot be used at the same time")
            data = json.dumps(kw["json"])
            headers.setdefault("Content-Type", "application/json")
        if isinstance(data, dict) or (
            isinstance(data, (tuple, list))
            and all(isinstance(pair, (list, tuple)) for pair in data)
        ):
            data = urlencode(data, doseq=True)
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        body = await _read_request_body(data)
        req = _request(method, str(address), headers, body)
        try:
            status, response_headers, content = await http.dispatch(req)
        except BackendTimeout as exc:
            raise mod.ServerTimeoutError(str(exc)) from exc
        except _Unmatched as exc:
            raise mod.ClientConnectionError(str(exc)) from exc
        except _Reset as exc:
            raise mod.ServerDisconnectedError(str(exc)) from exc
        info = mod.RequestInfo(address, req.method, multidict.CIMultiDictProxy(headers), address)
        response = AioResponse(mod, info, status, multidict.CIMultiDict(response_headers), content)
        raise_status = kw.get("raise_for_status")
        if raise_status is None:
            raise_status = session.raise_for_status
        if callable(raise_status):
            await raise_status(response)
        elif raise_status:
            response.raise_for_status()
        return response

    stack.enter_context(patch.object(mod.ClientSession, "_request", handle))
