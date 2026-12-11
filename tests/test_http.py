"""Every installed async HTTP client runs whole against the run's byte server."""

import asyncio
import importlib.util
from typing import Any

import pytest

pytest.importorskip("aiohttp")

from earful.core.backend import EffectBackend
from earful.core.ledger import Ledger
from earful.scripted.clock import left_the_clock, now_us, run_virtual
from earful.scripted.http import HttpRoute, virtual_http
from earful.scripted.kernel.context import RunContext
from earful.scripted.timing import WorldOrigin


@pytest.fixture(params=["httpx", "aiohttp"])
def client(request):
    """aiohttp, or httpx or httpx2: whichever of the family is installed."""
    if request.param == "httpx" and importlib.util.find_spec("httpx") is None:
        return pytest.importorskip("httpx2")
    return pytest.importorskip(request.param)


def _aiohttp(mod: Any) -> bool:
    return mod.__name__ == "aiohttp"


def _disconnected(mod: Any) -> type[Exception]:
    """What the client raises when a server closes the connection without an answer."""
    return mod.ServerDisconnectedError if _aiohttp(mod) else mod.RemoteProtocolError


def _context(*, faults=None, resets=None, setup=False, latencies=None):
    ledger = Ledger(now_us, buffer_before_start=setup)
    if not setup:
        ledger.append("harness", "run.start")
    errors: list[str] = []
    backend = EffectBackend(
        ledger, mode="keyed", faults=faults, latencies_us=latencies or {}, errors=errors
    )
    return RunContext(
        ledger,
        True,
        errors,
        backend,
        lambda _: {},
        lambda of: (resets or {}) if of == "http.connection_reset" else {},
        WorldOrigin(ledger),
        asyncio.Event(),
    )


async def _send(mod, method, path, *, body=b"", headers=None):
    url = "https://bistro.example" + path
    if not _aiohttp(mod):
        async with mod.AsyncClient() as client:
            response = await client.request(method, url, content=body, headers=headers)
        return response.status_code, response.headers, response.content
    async with mod.ClientSession() as client:
        response = await client.request(method, url, data=body, headers=headers)
        content = await response.read()
        if response.status >= 400:
            with pytest.raises(mod.ClientResponseError) as exc:
                response.raise_for_status()
            assert exc.value.status == response.status
        return response.status, response.headers, content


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


def test_backend_error_drop_and_idempotency(client):
    async def scenario():
        run = _context(
            faults={1: ("backend.error", None), 2: ("backend.drop", 75_000)},
            latencies={3: 250_000},
        )
        route = HttpRoute("post", "/book/{id}", intent="booking")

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
            before = now_us()
            with pytest.raises(_disconnected(client)):
                await send()
            assert now_us() - before == 75_000  # the drop's time: the server closes then
            before = now_us()
            assert b'"R1"' in (await send())[2]
            assert now_us() - before == 250_000
            assert b'"R1"' in (await send())[2]
        assert run.backend.commits("booking") == 1
        requested = [e["data"] for e in run.ledger.events if e["kind"] == "effect.requested"]
        assert all(
            e["key"] == "reservation" and e["payload"] == {"id": "one", "party": 4}
            for e in requested
        )
        assert sum(e["kind"] == "effect.deduplicated" for e in run.ledger.events) == 1

    run_virtual(scenario)


def test_a_backend_timeout_on_an_http_write_is_refused_by_name(client):
    async def scenario():
        run = _context(faults={1: ("backend.timeout", 50_000)})
        with virtual_http([HttpRoute("POST", "/book", intent="booking")], run):
            assert (await _send(client, "POST", "/book"))[0] == 500
            # A retry advances past the refused write slot instead of sticking on write 1.
            assert (await _send(client, "POST", "/book"))[0] == 200
        assert run.errors[0].startswith("backend.timeout is refused on an HTTP route")
        assert "`http.connection_reset` with a time" in run.errors[0]
        assert len(run.errors) == 1
        assert run.backend.commits("booking") == 1

    run_virtual(scenario)


def test_idempotent_http_methods_deduplicate_in_plain_mode(client):
    async def scenario():
        ledger = Ledger(now_us)
        ledger.append("harness", "run.start")
        errors: list[str] = []
        backend = EffectBackend(ledger, mode="plain", errors=errors)
        run = RunContext(
            ledger,
            True,
            errors,
            backend,
            lambda _: {},
            lambda _: {},
            WorldOrigin(ledger),
            asyncio.Event(),
        )
        route = HttpRoute("*", "/resource", intent="sync", key_header=None)
        with virtual_http([route], run):
            for method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS"):
                assert (await _send(client, method, "/resource"))[0] == 200
                assert (await _send(client, method, "/resource"))[0] == 200
        assert backend.commits("sync") == 5
        deduped = [e for e in ledger.events if e["kind"] == "effect.deduplicated"]
        assert len(deduped) == 5

    run_virtual(scenario)


@pytest.mark.parametrize("reset", [None, 50_000])
def test_connection_reset_and_setup_ledger(client, reset):
    async def scenario():
        run = _context(resets={1: reset}, setup=True)
        route = HttpRoute("*", "/book", intent="booking")
        with virtual_http([route], run) as http:
            with pytest.raises(_disconnected(client)):
                await _send(client, "POST", "/book")
            assert now_us() == (reset or 0)
            assert run.ledger.events == []
            run.ledger.append("harness", "run.start")
            http.flush_pre_start()
        kinds = [e["kind"] for e in run.ledger.events]
        assert kinds[:2] == ["run.start", "http.requested"]
        assert kinds.count("provider.fault_injected") == 1
        assert run.backend.commits("booking") == int(reset is not None)
        if reset is not None:  # read and applied at read, then closed without an answer
            assert kinds.index("effect.committed") < kinds.index("provider.fault_injected")

    run_virtual(scenario)


def test_unmatched_and_sync_calls_fail_without_network(client):
    async def scenario():
        run = _context()
        with virtual_http([], run):
            for _ in range(2):
                assert (await _send(client, "GET", "/unknown"))[0] == 404
            if not _aiohttp(client):
                with client.Client() as sync, pytest.raises(client.ConnectError, match="Async"):
                    sync.get("https://bistro.example/unknown")
        assert run.errors[0].startswith("unmatched HTTP request GET https://bistro.example/unknown")
        assert len(run.errors) == (1 if _aiohttp(client) else 2)
        assert not left_the_clock(asyncio.get_running_loop())

    run_virtual(scenario)


def test_aiohttp_posts_streamed_request_bodies_to_the_route():
    aiohttp = pytest.importorskip("aiohttp")
    import io

    async def parts():
        yield "café".encode()
        yield memoryview(b"!")

    async def text_parts():
        yield "café!"

    async def main():
        route = HttpRoute("POST", "/append", response=lambda req: req.body)
        with virtual_http([route], _context()):
            async with aiohttp.ClientSession() as session:
                for body in (parts(), io.StringIO("café!"), io.BytesIO("café!".encode())):
                    reply = await session.post("http://bistro.example/append", data=body)
                    assert await reply.read() == "café!".encode()
                # aiohttp's own writer refuses these, as it does against any server.
                for body, error in (
                    (text_parts(), aiohttp.ClientConnectionError),
                    (["café", bytearray(b"!")], TypeError),
                    (iter(("café", b"!")), TypeError),
                ):
                    with pytest.raises(error):
                        await session.post("http://bistro.example/append", data=body)

    run_virtual(main)


def test_an_aiohttp_request_is_answered_with_aiohttps_own_response():
    aiohttp = pytest.importorskip("aiohttp")

    async def scenario():
        route = HttpRoute("get", "/menu", response=(200, {"Content-Type": "text/plain"}, b"a\nbc"))
        with virtual_http([route], _context()):
            async with (
                aiohttp.ClientSession() as session,
                session.get("https://bistro.example/menu") as response,
            ):
                assert type(response) is aiohttp.ClientResponse
                assert response.content_length == 4
                assert await response.content.readline() == b"a\n"
                assert [line async for line in response.content] == [b"bc"]

    run_virtual(scenario)
