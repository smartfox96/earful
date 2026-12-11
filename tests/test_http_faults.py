"""A fault on an HTTP route is something a server does: one table (``case_rules.HTTP_FAULTS``)
says what, the docs show it, the search adds its rows, and every row gives each installed client
the result measured on aiohttp 3.13 and 3.14, httpx 0.28 and httpx2 2.16 and 2.17."""

import asyncio
import importlib.util
import re
import socket
import struct
from pathlib import Path

import pytest

pytest.importorskip("aiohttp")

from earful.core.backend import EffectBackend
from earful.core.ledger import Ledger
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.http import HttpRoute, virtual_http
from earful.scripted.kernel.context import RunContext
from earful.scripted.timing import WorldOrigin

ROOT = Path(__file__).resolve().parents[1]
ROWS = ROOT / "tests" / "http_rows"
URL = "https://api.example/bookings/7"
T_US = 2_000_000
# row -> (backend faults, provider faults, declared latency of write 1, stalls applied)
DECLARED = {
    "ok": ({}, {}, 0, frozenset()),
    "latency": ({}, {}, T_US, frozenset()),
    "error": ({1: ("backend.error", None)}, {}, 0, frozenset()),
    "stall": ({1: ("backend.stall", None)}, {}, 0, frozenset()),
    "stall_ap": ({1: ("backend.stall", None)}, {}, 0, frozenset({1})),
    "drop": ({1: ("backend.drop", T_US)}, {}, 0, frozenset()),
    "reset0": ({}, {"http.connection_reset": {1: None}}, 0, frozenset()),
    "resetT": ({}, {"http.connection_reset": {1: T_US}}, 0, frozenset()),
    "ate": ({1: ("backend.applied_then_error", None)}, {}, 0, frozenset()),
    "refused": ({}, {"http.connection_refused": {1: None}}, 0, frozenset()),
    "abort": ({}, {"http.connection_aborted": {1: T_US}}, 0, frozenset()),
}
VARIANTS = ("none", "client1", "waitfor1", "shield1", "retry3", "background")
SHOWN = {
    "http.requested": "read",
    "effect.committed": "applied",
    "effect.deduplicated": "deduplicated",
    "effect.failed": "failed",
    "provider.fault_injected": "fault",
    "http.client_closed": "close seen",
}


def _context(row):
    faults, provider, latency, applied = DECLARED[row]
    ledger = Ledger(now_us)
    ledger.append("harness", "run.start")
    errors: list[str] = []
    backend = EffectBackend(
        ledger,
        faults=faults,
        latencies_us={1: latency} if latency else {},
        stalls_applied=applied,
        errors=errors,
    )
    declared = lambda of: dict(provider.get(of, {}))
    return RunContext(
        ledger, True, errors, backend, lambda _: {}, declared, WorldOrigin(ledger), asyncio.Event()
    )


def _client(family):
    """The installed client of ``family``: aiohttp, or httpx or httpx2."""
    if family == "aiohttp":
        return pytest.importorskip("aiohttp")
    return pytest.importorskip("httpx" if importlib.util.find_spec("httpx") else "httpx2")


def _calls(family):
    """One request as ordinary tool code makes it, with the client's default timeout, 1 s,
    or none at all ("off"), and the errors such code catches."""
    mod = _client(family)
    if family == "aiohttp":

        async def call(method, timeout):
            given = {"off": mod.ClientTimeout(total=None), 1.0: mod.ClientTimeout(total=1)}
            kw = {} if timeout == "default" else {"timeout": given[timeout]}
            async with mod.ClientSession(**kw) as s, s.request(method, URL, json={"p": 2}) as r:
                await r.read()
                return r.status

        return call, (mod.ClientError, asyncio.TimeoutError)

    async def call(method, timeout):
        kw = {} if timeout == "default" else {"timeout": None if timeout == "off" else timeout}
        async with mod.AsyncClient(**kw) as c:
            return (await c.request(method, URL, json={"p": 2})).status_code

    return call, (mod.HTTPError, asyncio.TimeoutError)


def _name(exc):
    return f"{type(exc).__module__.split('.')[0].replace('httpx2', 'httpx')}.{type(exc).__name__}"


async def _tool(variant, method, call, errors, background):
    if variant == "none":
        return await call(method, "default")
    if variant == "client1":
        return await call(method, 1.0)
    if variant == "waitfor1":
        return await asyncio.wait_for(call(method, "off"), 1)
    if variant == "shield1":
        task = asyncio.ensure_future(call(method, "default"))
        background.append(task)
        try:
            return await asyncio.wait_for(asyncio.shield(task), 1)
        except asyncio.TimeoutError:
            return "pending"
    if variant == "retry3":
        seen = []
        for _ in range(3):
            try:
                return f"{await call(method, 1.0)} after {seen}"
            except errors as exc:
                seen.append(_name(exc))
        return f"gave up after {seen}"
    background.append(asyncio.ensure_future(call(method, "default")))
    return "queued"


def _view(run, t0):
    out = []
    for e in run.ledger.events:
        if e["kind"] in SHOWN:
            n = e["data"].get("request", e["data"].get("nth"))
            what = SHOWN[e["kind"]]
            if e["kind"] == "provider.fault_injected":
                what += " " + e["data"]["of"].split(".")[-1]
            out.append(f"{what} #{n} {round(e['t_us'] / 1e6 - t0, 3)}")
    return "; ".join(out)


async def _row(row, variant, method, call, errors):
    loop = asyncio.get_running_loop()
    run = _context(row)
    with virtual_http([HttpRoute("*", URL, intent="book")], run):
        t0 = loop.time()
        background: list[asyncio.Future] = []
        task = loop.create_task(_tool(variant, method, call, errors, background))
        await asyncio.wait({task}, timeout=400)
        got = (
            f"raised {_name(task.exception())}" if task.exception() else f"returned {task.result()}"
        )
        got += f" at {round(loop.time() - t0, 3)}"
        for each in background:
            await asyncio.wait({each}, timeout=400)
            outcome = (
                f"raised {_name(each.exception())}"
                if each.exception()
                else f"returned {each.result()}"
            )
            got += f" | bg {outcome} at {round(loop.time() - t0, 3)}"
        await asyncio.sleep(5)
        return f"{row} {variant} {method} {got}\n    server: {_view(run, t0)}"


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_every_row_gives_each_client_the_measured_result(family):
    """Six kinds of tool code and two methods under every row, against the file of results
    measured on the paper seams and on this server (proto/r4b1/p_rows.py)."""
    call, errors = _calls(family)

    async def every():
        return [
            await _row(row, variant, method, call, errors)
            for row in DECLARED
            for variant in VARIANTS
            for method in ("POST", "PUT")
        ]

    got = run_virtual(every, seed=0, inline_default_executor=True)
    expected = (ROWS / f"{family}.txt").read_text().splitlines()
    timeout = _name(asyncio.TimeoutError())
    assert "\n".join(got).splitlines() == [
        line.replace("builtins.TimeoutError", timeout) for line in expected
    ]


def _loopback() -> socket.socket:
    try:
        listener = socket.create_server(("127.0.0.1", 0))
    except OSError as exc:
        pytest.skip(f"loopback is not allowed here: {exc}")
    return listener


@pytest.mark.parametrize("family", ["aiohttp", "httpx"])
def test_a_real_server_that_closes_or_resets_gives_the_classes_the_rows_give(family):
    """On loopback and the real clock: an end of file without an answer, a reset, and a
    refused connection give the classes that the drop, abort and refused rows give."""
    mod = _client(family)
    listener = _loopback()
    port = listener.getsockname()[1]
    listener.close()
    url = f"http://127.0.0.1:{port}/b"

    async def serve(mode: str) -> str:
        async def handle(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            length = re.search(rb"(?i)content-length: *(\d+)", head)
            await reader.readexactly(int(length.group(1)) if length else 0)  # the whole request
            if mode == "reset":
                sock = writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                writer.transport.abort()
            else:
                writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", port)
        try:
            return await _post(mod, url)
        finally:
            server.close()
            await server.wait_closed()

    async def every():
        return [await serve("close"), await serve("reset"), await _post(mod, url)]

    found = asyncio.run(every())
    rows = (ROWS / f"{family}.txt").read_text()
    for row, kind in zip(("drop", "abort", "refused"), found):
        assert re.search(rf"^{row} none POST raised \w+\.{kind} ", rows, re.MULTILINE), (row, kind)


async def _post(mod, url) -> str:
    """The class a POST raises, as ordinary code sees it."""
    try:
        if mod.__name__ == "aiohttp":
            async with mod.ClientSession() as s, s.post(url, data=b"{}") as r:
                return str(r.status)
        async with mod.AsyncClient() as c:
            return str((await c.post(url, content=b"{}")).status_code)
    except Exception as exc:  # noqa: BLE001 - the class is the result
        return type(exc).__name__
