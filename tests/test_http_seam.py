"""The client runs whole and Earful is the server: ordinary client code gets what a server would
give it, at the right virtual time, on every installed release of aiohttp, httpx and httpx2."""

import asyncio
import gzip
import importlib.util
import json
import sys
from importlib import import_module

import pytest

pytest.importorskip("aiohttp")

from earful.core.backend import EffectBackend
from earful.core.ledger import Ledger
from earful.scripted.clock import left_the_clock, now_us, run_virtual
from earful.scripted.http import HttpRoute, virtual_http
from earful.scripted.kernel.context import RunContext
from earful.scripted.timing import WorldOrigin

BIG = {"items": [{"n": n, "name": "x" * 40} for n in range(4000)]}


def _context(refused=None):
    ledger = Ledger(now_us)
    ledger.append("harness", "run.start")
    errors: list[str] = []
    declared = lambda of: dict(refused or {}) if of == "http.connection_refused" else {}
    return RunContext(
        ledger,
        True,
        errors,
        EffectBackend(ledger, errors=errors),
        lambda _: {},
        declared,
        WorldOrigin(ledger),
        asyncio.Event(),
    )


def _echo(req):
    return {"cookie": req.headers.get("cookie"), "auth": req.headers.get("authorization")}


ROUTES = [
    HttpRoute("GET", "/items/7", response={"id": 7}),
    HttpRoute("POST", "/echo", response=lambda req: {"got": req.body.decode()}),
    HttpRoute("GET", "/slow", latency=5.0, response={"ok": True}),
    HttpRoute("GET", "/login", response=(200, {"Set-Cookie": "sid=abc; Path=/"}, b"in")),
    HttpRoute("GET", "/whoami", response=_echo),
    HttpRoute("GET", "/old", response=(302, {"Location": "/new"}, b"")),
    HttpRoute("GET", "/new", response=(200, {}, b"new place")),
    HttpRoute("GET", "/big", response=BIG),
    HttpRoute(
        "GET", "/zipped", response=(200, {"Content-Encoding": "gzip"}, gzip.compress(b"plain"))
    ),
    HttpRoute("GET", "/raises", response=lambda req: 1 / 0),
    HttpRoute("GET", "/unframed", response=(200, {"X-Bad": "a\nb"}, b"")),
]


def _family(name):
    if name == "aiohttp":
        return pytest.importorskip("aiohttp")
    return pytest.importorskip("httpx" if importlib.util.find_spec("httpx") else "httpx2")


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_unmatched_http_names_the_caller_and_suggests_a_route_for_each_kind(family):
    from earful.core.backend import current_tool

    client = _family(family)

    async def scenario():
        run = _context()
        with virtual_http([], run):
            calls = (
                ("https://bistro.example/book?token=secret", 1),
                ("https://otel.example/v1/traces", None),
            )
            if family == "aiohttp":
                async with client.ClientSession() as session:
                    for url, tool in calls:
                        tok = current_tool.set(tool)
                        try:
                            async with session.post(url) as response:
                                assert response.status == 404
                                assert await response.text() == run.errors[-1]
                        finally:
                            current_tool.reset(tok)
            else:
                async with client.AsyncClient() as session:
                    for url, tool in calls:
                        tok = current_tool.set(tool)
                        try:
                            response = await session.post(url)
                            assert response.status_code == 404 and response.text == run.errors[-1]
                        finally:
                            current_tool.reset(tok)
        return run.errors

    write, telemetry = run_virtual(scenario)
    assert "test_http_seam.py:" in write and "test_http_seam.py:" in telemetry
    assert 'HttpRoute("POST", "https://bistro.example/book", intent="intent"' in write
    assert 'HttpRoute("*", "https://otel.example/*", response={})' in telemetry
    assert "token=secret" not in write


def test_sync_http_names_the_caller_and_keeps_the_fix_when_the_exception_is_caught():
    client = _family("httpx")

    async def scenario():
        run = _context()
        with (
            virtual_http([], run),
            client.Client() as sync,
            pytest.raises(client.ConnectError) as caught,
        ):
            sync.get("https://bistro.example/health")
        (recorded,) = run.errors
        assert str(caught.value) == recorded
        return recorded

    shown = run_virtual(scenario)
    assert "test_http_seam.py:" in shown and "AsyncClient" in shown
    assert 'HttpRoute("*", "https://bistro.example/*", response={})' in shown
    assert 'effects={"tool": Effect("intent")}' in shown


async def _aiohttp_features(aiohttp, run):
    out: dict[str, object] = {}
    loop = asyncio.get_running_loop()
    trace, seen = aiohttp.TraceConfig(), []

    async def on_end(_session, _context, params):
        seen.append(params.response.status)

    trace.on_request_end.append(on_end)
    dumps = lambda value: json.dumps(value, default=str)
    async with aiohttp.ClientSession(
        "https://bistro.example", json_serialize=dumps, trace_configs=[trace]
    ) as s:
        async with s.get("/items/7") as r:
            out["get"] = (r.status, await r.json(), type(r) is aiohttp.ClientResponse)
        async with s.post("/echo", json={"when": __import__("datetime").date(2026, 1, 2)}) as r:
            out["custom json"] = (await r.json())["got"]
        start = loop.time()
        try:
            async with s.get("/slow", timeout=aiohttp.ClientTimeout(total=1)):
                pass
        except asyncio.TimeoutError as exc:
            out["total timeout"] = (type(exc).__name__, loop.time() - start)
        start = loop.time()
        try:
            async with s.get("/slow", timeout=aiohttp.ClientTimeout(sock_read=0.75)):
                pass
        except aiohttp.SocketTimeoutError as exc:
            out["read timeout"] = (type(exc).__name__, loop.time() - start)
        async with s.get("/login"), s.get("/whoami") as r:
            out["cookie"] = (await r.json())["cookie"]
        async with s.get("/whoami", auth=aiohttp.BasicAuth("u", "p")) as r:
            out["auth"] = (await r.json())["auth"]
        async with s.get("/old") as r:
            out["redirect"] = (r.status, await r.text(), [h.status for h in r.history])
        async with s.get("/big") as r:
            out["big"] = len((await r.json())["items"])
        async with s.get("/zipped") as r:
            out["gzip"] = await r.text()
        async with s.head("/items/7") as r:
            out["head"] = (r.status, r.headers.get("Content-Length"), await r.read())
        async with s.post("/echo", data=b"x" * 10, expect100=True) as r:
            out["100 continue"] = (await r.json())["got"]
        out["traces"] = len(seen)
        for path in ("/raises", "/unframed"):
            async with s.get(path) as r:
                out[path] = r.status
    return out


async def _httpx_features(httpx, run):
    out: dict[str, object] = {}
    loop = asyncio.get_running_loop()
    seen: list[int] = []

    async def hook(response):
        seen.append(response.status_code)

    async with httpx.AsyncClient(
        base_url="https://bistro.example", event_hooks={"response": [hook]}
    ) as c:
        r = await c.get("/items/7")
        out["get"] = (r.status_code, r.json(), True)
        out["custom json"] = (await c.post("/echo", json={"a": 1})).json()["got"]
        start = loop.time()
        try:
            await c.get("/slow", timeout=1.0)
        except httpx.ReadTimeout as exc:
            out["total timeout"] = (type(exc).__name__, loop.time() - start)
        await c.get("/login")
        out["cookie"] = (await c.get("/whoami")).json()["cookie"]
        out["auth"] = (await c.get("/whoami", auth=("u", "p"))).json()["auth"]
        r = await c.get("/old", follow_redirects=True)
        out["redirect"] = (r.status_code, r.text, [h.status_code for h in r.history])
        out["big"] = len((await c.get("/big")).json()["items"])
        out["gzip"] = (await c.get("/zipped")).text
        r = await c.head("/items/7")
        out["head"] = (r.status_code, r.headers.get("content-length"), r.content)
        out["traces"] = len(seen)
        for path in ("/raises", "/unframed"):
            out[path] = (await c.get(path)).status_code
    return out


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_ordinary_client_code_gets_what_a_server_gives_at_its_virtual_time(family):
    mod = _family(family)

    async def scenario():
        run = _context()
        with virtual_http(ROUTES, run):
            features = _aiohttp_features if family == "aiohttp" else _httpx_features
            got = await features(mod, run)
        assert not left_the_clock(asyncio.get_running_loop())
        return got, run.errors

    got, errors = run_virtual(scenario, inline_default_executor=True)
    assert got["get"] == (200, {"id": 7}, True)
    assert got["custom json"] in ('{"when": "2026-01-02"}', '{"a":1}')
    assert got["total timeout"] == (
        ("TimeoutError", 1.0) if family == "aiohttp" else ("ReadTimeout", 1.0)
    )
    assert got.get("read timeout", ("SocketTimeoutError", 0.75)) == ("SocketTimeoutError", 0.75)
    assert got["cookie"] == "sid=abc"
    assert got["auth"] == "Basic dTpw"
    assert got["redirect"] == (200, "new place", [302])
    assert got["big"] == 4000
    assert got["gzip"] == "plain"
    assert got["head"][:2] == (200, str(len(b'{"id": 7}'))) and got["head"][2] == b""
    assert got.get("100 continue", "x" * 10) == "x" * 10
    assert got["traces"] >= 10
    assert (got["/raises"], got["/unframed"]) == (500, 500)
    raised, unframed = errors
    assert raised.startswith("HTTP route GET /raises raised ZeroDivisionError")
    assert unframed.startswith("the answer to request") and "cannot be framed" in unframed


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_keep_alive_expires_on_the_virtual_clock(family):
    mod = _family(family)

    async def two_requests(gap: float) -> int:
        run = _context()
        with virtual_http([HttpRoute("GET", "/items/7", response={})], run):
            if family == "aiohttp":
                connector = mod.TCPConnector(keepalive_timeout=15)
                async with mod.ClientSession(connector=connector) as s:
                    for _ in range(2):
                        async with s.get("https://bistro.example/items/7") as r:
                            await r.read()
                        await asyncio.sleep(gap)
            else:
                async with mod.AsyncClient(limits=mod.Limits(keepalive_expiry=15)) as c:
                    for _ in range(2):
                        await c.get("https://bistro.example/items/7")
                        await asyncio.sleep(gap)
        return max(e["data"]["connection"] for e in run.ledger.events if "connection" in e["data"])

    async def scenario():
        return await two_requests(10.0), await two_requests(20.0)

    assert run_virtual(scenario, inline_default_executor=True) == (1, 2)


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_a_refused_connection_is_the_clients_own_connect_error_and_its_retry_connects(family):
    mod = _family(family)

    async def scenario():
        run = _context(refused={1: None})
        with virtual_http([HttpRoute("GET", "/items/7", response={"id": 7})], run):
            if family == "aiohttp":
                async with mod.ClientSession() as s:
                    with pytest.raises(mod.ClientConnectorError):
                        await s.get("https://bistro.example/items/7")
                    async with s.get("https://bistro.example/items/7") as r:
                        status = r.status
            else:
                transport = mod.AsyncHTTPTransport(retries=1)
                async with mod.AsyncClient(transport=transport) as c:
                    status = (await c.get("https://bistro.example/items/7")).status_code
        injected = [
            e["data"]["of"] for e in run.ledger.events if e["kind"] == "provider.fault_injected"
        ]
        return status, injected, run.errors

    assert run_virtual(scenario) == (200, ["http.connection_refused"], [])


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_a_unix_socket_is_refused_by_name(family, tmp_path):
    mod = _family(family)

    async def scenario():
        run = _context()
        with virtual_http([], run):
            path = str(tmp_path / "s.sock")
            if family == "aiohttp":
                async with mod.ClientSession(connector=mod.UnixConnector(path=path)) as s:
                    with pytest.raises(mod.ClientConnectorError):
                        await s.get("http://bistro.example/items/7")
            else:
                transport = mod.AsyncHTTPTransport(uds=path)
                async with mod.AsyncClient(transport=transport) as c:
                    with pytest.raises(mod.ConnectError):
                        await c.get("http://bistro.example/items/7")
        return run.errors

    (error,) = run_virtual(scenario)
    assert "is refused: Earful answers HTTP over TCP" in error


def test_a_client_built_before_the_run_is_answered_in_it():
    httpx = _family("httpx")
    client = httpx.AsyncClient()

    async def scenario():
        with virtual_http([HttpRoute("GET", "/items/7", response={"id": 7})], _context()):
            async with client:
                return (await client.get("https://bistro.example/items/7")).json()

    assert run_virtual(scenario) == {"id": 7}


def _order(mod) -> str:
    """Whether the write's request is recorded before a world event that its caller's step
    scheduled just before the call, as the caller's own step would be."""

    async def scenario():
        run = _context()
        loop = asyncio.get_running_loop()
        with virtual_http([HttpRoute("POST", "/b", intent="b")], run):
            loop.call_soon(lambda: run.ledger.append("world", "user.hangup"))
            if mod.__name__ == "aiohttp":
                async with mod.ClientSession() as s, s.post("https://api.example/b", json={}) as r:
                    await r.read()
            else:
                async with mod.AsyncClient() as c:
                    await c.post("https://api.example/b", json={})
        kinds = [
            e["kind"] for e in run.ledger.events if e["kind"] in ("http.requested", "user.hangup")
        ]
        return "in the step" if kinds[0] == "http.requested" else "after the step"

    return run_virtual(scenario)


INSTALLED_CLIENTS = [
    name for name in ("aiohttp", "httpx", "httpx2") if importlib.util.find_spec(name) is not None
]


@pytest.mark.parametrize("name", INSTALLED_CLIENTS)
def test_the_write_order_of_each_client_release_is_the_one_the_checker_assumes(name):
    """A1 at an exact tie is 'cannot judge' for a client whose request reaches the server after
    its caller's step: measured here on the installed release."""
    assert len(INSTALLED_CLIENTS) >= 2
    deferred = name == "httpx" or (name == "aiohttp" and sys.version_info < (3, 12))
    assert _order(import_module(name)) == ("after the step" if deferred else "in the step")


def test_a_release_without_the_seams_name_is_refused_with_the_name(monkeypatch):
    aiohttp_connector = pytest.importorskip("aiohttp.connector")
    monkeypatch.delattr(aiohttp_connector, "monotonic")

    async def scenario():
        with virtual_http([], _context()):
            pass

    with pytest.raises(ImportError, match="aiohttp.connector.monotonic"):
        run_virtual(scenario)


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_host_proxy_env_is_scrubbed_and_explicit_proxy_or_websocket_is_refused_by_name(
    family, monkeypatch
):
    mod = _family(family)
    monkeypatch.setenv("HTTP_PROXY", "http://ambient-proxy.example:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://ambient-proxy.example:8443")

    async def scenario():
        run = _context()
        with virtual_http([HttpRoute("GET", "/ok", response={"ok": True})], run):
            if family == "aiohttp":
                # Ambient env proxy is scrubbed so trust_env=True connects directly.
                async with mod.ClientSession(trust_env=True) as s:
                    async with s.get("https://bistro.example/ok") as r:
                        assert r.status == 200 and await r.json() == {"ok": True}
                    with pytest.raises(mod.ClientConnectorError):
                        await s.get("https://bistro.example/ok", proxy="http://explicit.proxy:8080")
                    with pytest.raises(mod.WSServerHandshakeError) as ws_exc:
                        await s.ws_connect("wss://bistro.example/stream")
                    assert ws_exc.value.status == 426
            else:
                async with mod.AsyncClient() as c:
                    r = await c.get("https://bistro.example/ok")
                    assert r.status_code == 200 and r.json() == {"ok": True}
                    ws = await c.get(
                        "https://bistro.example/stream",
                        headers={"Connection": "Upgrade", "Upgrade": "websocket"},
                    )
                    assert ws.status_code == 426
                async with mod.AsyncClient(proxy="http://explicit.proxy:8080") as proxied:
                    # http:// through an HTTP proxy sends absolute-URI form; https:// sends CONNECT.
                    p_http = await proxied.get("http://bistro.example/ok")
                    assert p_http.status_code == 407
                    with pytest.raises(mod.ProxyError):
                        await proxied.get("https://bistro.example/ok")
        return run.errors

    errors = run_virtual(scenario, inline_default_executor=True)
    assert any("Earful answers target hosts directly without an HTTP proxy" in e for e in errors)
    assert any(
        "WebSocket upgrade to https://bistro.example/stream is not answered by HttpRoute" in e
        for e in errors
    )
