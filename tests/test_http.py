"""Both HTTP transport seams work with or without optional libraries installed."""

import asyncio
import importlib.util
import sys
from importlib import import_module
from importlib.machinery import ModuleSpec
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.parse import urlencode, urljoin

import pytest

from earful.core.backend import EffectBackend
from earful.core.ledger import Ledger
from earful.scripted.clock import left_the_clock, now_us, run_virtual
from earful.scripted.http import HttpRoute, check_http_routes, virtual_http
from earful.scripted.kernel.context import RunContext
from earful.scripted.timing import WorldOrigin


class _ClientError(Exception):
    def __init__(self, *args, **kwargs):
        super().__init__(*args)
        self.__dict__.update(kwargs)


def _module(monkeypatch, name, **attrs):
    mod = ModuleType(name)
    mod.__spec__ = ModuleSpec(name, loader=None)
    mod.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, name, mod)
    return mod


@pytest.fixture(params=["httpx", "aiohttp"])
def client(request, monkeypatch):
    name = request.param
    if importlib.util.find_spec(name) is not None:
        return import_module(name)

    class Timeout(_ClientError):
        pass

    class Reset(_ClientError):
        pass

    if name == "httpx":

        class AsyncClient:
            def _transport_for_url(self, url):
                raise AssertionError(f"network call to {url}")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                pass

            async def request(self, method, url, *, content=b"", headers=None):
                return await self._transport_for_url(url)(
                    SimpleNamespace(method=method, url=url, content=content, headers=headers or {})
                )

        class Client:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                pass

            def _send_single_request(self, req):
                raise AssertionError(f"network call to {req.url}")

            def get(self, url):
                return self._send_single_request(SimpleNamespace(method="GET", url=url))

        def response(status_code, **attrs):
            return SimpleNamespace(status_code=status_code, **attrs)

        return _module(
            monkeypatch,
            name,
            AsyncClient=AsyncClient,
            Client=Client,
            MockTransport=lambda handle: handle,
            Response=response,
            ReadTimeout=Timeout,
            RemoteProtocolError=Reset,
            ConnectError=_ClientError,
        )

    class URL(str):
        def extend_query(self, params):
            return URL(f"{self}?{urlencode(params, doseq=True)}")

    class ClientSession:
        closed = False
        raise_for_status = False

        def __init__(self, base_url=None):
            self.base_url = base_url or ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            self.closed = True

        def _build_url(self, url):
            return URL(urljoin(self.base_url, url))

        def _prepare_headers(self, headers):
            return dict(headers or {})

        async def _request(self, method, url, **kw):
            raise AssertionError(f"network call to {url}")

        def post(self, url, **kw):
            return self.request("POST", url, **kw)

        def request(self, method, url, **kw):
            return self._request(method, url, **kw)

    if importlib.util.find_spec("multidict") is None:
        _module(monkeypatch, "multidict", CIMultiDict=dict, CIMultiDictProxy=dict)
    return _module(
        monkeypatch,
        name,
        ClientSession=ClientSession,
        ServerTimeoutError=Timeout,
        ServerDisconnectedError=Reset,
        ClientConnectionError=_ClientError,
        ClientResponseError=_ClientError,
        RequestInfo=lambda url, method, headers, real_url: SimpleNamespace(
            url=url,
            method=method,
            headers=headers,
            real_url=real_url,
        ),
    )


def _context(*, faults=None, resets=None, setup=False):
    ledger = Ledger(now_us, buffer_before_start=setup)
    if not setup:
        ledger.append("harness", "run.start")
    backend = EffectBackend(
        ledger,
        mode="keyed",
        faults=faults,
        latencies_us={2: 250_000} if faults else {},
    )
    return RunContext(
        ledger,
        True,
        [],
        backend,
        lambda _: {},
        lambda _: resets or {},
        WorldOrigin(ledger),
        asyncio.Event(),
    )


async def _send(mod, method, path, *, body=b"", headers=None):
    url = "https://bistro.example" + path
    if mod.__name__ == "httpx":
        async with mod.AsyncClient() as client:
            response = await client.request(method, url, content=body, headers=headers)
        return response.status_code, response.headers, response.content
    async with mod.ClientSession() as client:
        response = await client.request(method, url, data=body, headers=headers)
        if response.status >= 400:
            with pytest.raises(mod.ClientResponseError) as exc:
                response.raise_for_status()
            assert exc.value.status == response.status
        return response.status, response.headers, await response.read()


def test_paths_globs_query_and_response(client):
    async def scenario():
        run = _context()
        seen = []

        def inspect(req):
            seen.append(req)
            return (202, {"X-Test": "yes"}, b"body")

        with virtual_http(
            [HttpRoute("get", "https://*.example/path/{item}", response=inspect)], run
        ):
            status, headers, body = await _send(client, "GET", "/path/a%20b?tag=x&tag=")
            assert (status, body) == (202, b"body")
            assert {k.lower(): v for k, v in headers.items()}["x-test"] == "yes"
        assert seen[0].path_params == {"item": "a b"}
        assert seen[0].query == {"tag": ("x", "")}
        assert run.backend.commits("booking") == 0
        assert not left_the_clock(asyncio.get_running_loop())
        assert asyncio.get_running_loop().executor_calls == 0

    run_virtual(scenario)


def test_backend_error_timeout_drop_and_idempotency(client):
    async def scenario():
        run = _context(
            faults={
                1: ("backend.error", None),
                2: ("backend.timeout", 50_000),
                3: ("backend.drop", 75_000),
            }
        )
        route = HttpRoute("post", "/book/{id}", intent="booking", latency=0.3)
        timeout = client.ReadTimeout if client.__name__ == "httpx" else client.ServerTimeoutError

        async def send():
            return await _send(
                client,
                "POST",
                "/book/one",
                body=b'{"party": 4}',
                headers={"IdEmPoTeNcY-kEy": "reservation"},
            )

        with virtual_http([route], run):
            assert (await send())[0] == 503
            for elapsed in (50_000, 75_000):
                before = now_us()
                with pytest.raises(timeout):
                    await send()
                assert now_us() - before == elapsed
            assert b'"R1"' in (await send())[2]
        assert run.backend.commits("booking") == 1
        requested = [e["data"] for e in run.ledger.events if e["kind"] == "effect.requested"]
        assert all(
            e["key"] == "reservation" and e["payload"] == {"id": "one", "party": 4}
            for e in requested
        )
        assert sum(e["kind"] == "effect.deduplicated" for e in run.ledger.events) == 1

    run_virtual(scenario)


@pytest.mark.parametrize("reset", [None, 50_000])
def test_connection_reset_and_setup_ledger(client, reset):
    async def scenario():
        run = _context(resets={1: reset}, setup=True)
        route = HttpRoute("*", "/book", intent="booking")
        disconnected = (
            client.RemoteProtocolError
            if client.__name__ == "httpx"
            else client.ServerDisconnectedError
        )
        with virtual_http([route], run) as http:
            with pytest.raises(disconnected):
                await _send(client, "POST", "/book")
            assert now_us() == (reset or 0)
            assert run.ledger.events == []
            assert run.backend.commits("booking") == 0
            run.ledger.append("harness", "run.start")
            http.flush_pre_start()
            await http.settle()
        kinds = [e["kind"] for e in run.ledger.events]
        assert kinds[:2] == ["run.start", "http.requested"]
        assert kinds.count("provider.fault_injected") == 1
        assert run.backend.commits("booking") == int(reset is not None)
        if reset is not None:
            assert now_us() == 150_000
            assert kinds[-1] == "effect.committed"

    run_virtual(scenario)


def test_unmatched_and_sync_calls_fail_without_network(client):
    async def scenario():
        run = _context()
        httpx = client.__name__ == "httpx"
        error = client.ConnectError if httpx else client.ClientConnectionError
        with virtual_http([], run):
            for _ in range(2):
                with pytest.raises(error, match="unmatched HTTP request GET"):
                    await _send(client, "GET", "/unknown")
            if httpx:
                with client.Client() as sync, pytest.raises(error, match="use httpx.AsyncClient"):
                    sync.get("https://bistro.example/unknown")
        assert len(run.errors) == (2 if httpx else 1)
        assert not left_the_clock(asyncio.get_running_loop())

    run_virtual(scenario)


@pytest.mark.parametrize(
    "kw",
    [
        {"url": ""},
        {"method": ""},
        {"intent": ""},
        {"tools": "tool"},
        {"status": 600},
        {"error_status": 99},
        {"latency": -1},
    ],
)
def test_route_validation(kw: dict[str, Any]):
    with pytest.raises(ValueError):
        check_http_routes([HttpRoute(**{"method": "GET", "url": "/ok", **kw})])


@pytest.mark.parametrize("client", ["aiohttp"], indirect=True)
def test_aiohttp_posts_streamed_request_bodies_to_the_route(client):
    import io

    async def parts():
        yield "café"
        yield memoryview(b"!")

    async def main():
        route = HttpRoute("POST", "/append", response=lambda req: req.body)
        with virtual_http([route], _context()):
            async with client.ClientSession() as session:
                for body in (
                    parts(),
                    io.StringIO("café!"),
                    io.BytesIO("café!".encode()),
                    ["café", bytearray(b"!")],
                    iter(("café", b"!")),
                ):
                    reply = await session.post("http://bistro.example/append", data=body)
                    assert await reply.read() == "café!".encode()

    run_virtual(main)
