"""Regression tests for Workstream 3 pre-1.0.1 scripted kernel, HTTP, realtime, record & init."""

from __future__ import annotations

import _thread
import asyncio
import datetime
import io
import os
import socket
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pytest

from earful.core.backend import Effect
from earful.core.ledger import Ledger
from earful.core.semantic_vad import TurnDetectionSpec
from earful.scripted import patches
from earful.scripted.cassette import CassetteRecorder, _claims
from earful.scripted.clock import run_virtual
from earful.scripted.env import VirtualEnv, is_proxy_env
from earful.scripted.escape_hints import _http_route, is_application_path
from earful.scripted.http import HttpRoute, _normalize_url, check_http_routes
from earful.scripted.http_server import _redact_url
from earful.scripted.model import Reply
from earful.scripted.openai_chat import _messages, _stream, openai_chat_completer
from earful.scripted.parties.realtime import ScriptedRealtimeServer
from earful.scripted.parties.realtime_history import RealtimeHistory
from earful.scripted.parties.user import UserSpeech
from earful.scripted.scaffold import model_lines, placeholder
from earful.scripted.scaffold_target import FileTarget, entrypoint_kind
from earful.scripted.service_standin import install_effect_targets
from earful.scripted.timing import WorldOrigin


def test_virtual_env_scrubs_all_proxy_variants() -> None:
    assert is_proxy_env("WS_PROXY")
    assert is_proxy_env("WSS_PROXY")
    assert is_proxy_env("Https_Proxy")
    with patches.scope():
        patches.setitem(os.environ, "WS_PROXY", "http://proxy:8080")
        patches.setitem(os.environ, "Https_Proxy", "http://proxy:8080")
        with VirtualEnv():
            assert "WS_PROXY" not in os.environ
            assert "Https_Proxy" not in os.environ
        assert os.environ["WS_PROXY"] == "http://proxy:8080"
        assert os.environ["Https_Proxy"] == "http://proxy:8080"


def test_direct_time_imports_rebound_and_post_run_delegates_to_monkeypatch(monkeypatch) -> None:
    import types

    mod = types.ModuleType("_earful_test_time_user")
    mod.__dict__["time"] = time.time
    mod.__dict__["monotonic"] = time.monotonic
    sys.modules[mod.__name__] = mod
    try:
        seen_virtual: list[float] = []

        async def _inner() -> None:
            t1 = mod.__dict__["monotonic"]()
            await asyncio.sleep(1.0)
            t2 = mod.__dict__["monotonic"]()
            seen_virtual.append(t2 - t1)

        run_virtual(_inner, seed=1)
        assert seen_virtual == [pytest.approx(1.0, abs=1e-4)]

        # After virtual run exits, monkeypatching datetime/uuid/time is honored even by wrappers.
        fake_uuid = uuid.UUID(int=42)
        monkeypatch.setattr(uuid, "uuid4", lambda: fake_uuid)
        monkeypatch.setattr(time, "time", lambda: 12345.0)
        from earful.scripted.clock import _now
        from earful.scripted.entropy import _virtual_uuid4, _VirtualDatetime

        assert _virtual_uuid4() == fake_uuid
        assert _now() == 12345.0
        fixed_dt = datetime.datetime(2025, 1, 2, 3, 4, 5)

        class _FakeDT(datetime.datetime):
            @classmethod
            def now(cls, tz: Any = None) -> Any:
                return fixed_dt

        monkeypatch.setattr(datetime, "datetime", _FakeDT)
        assert _VirtualDatetime.now() == fixed_dt
    finally:
        sys.modules.pop(mod.__name__, None)


def test_af_unix_blocked_and_raw_daemon_thread_honored(tmp_path: Path) -> None:
    if hasattr(socket, "AF_UNIX"):
        sock_path = str(tmp_path / "test.sock")

        async def _try_unix() -> None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                with pytest.raises(OSError, match="blocked on the virtual clock"):
                    s.connect(sock_path)
            finally:
                s.close()

        run_virtual(_try_unix, seed=1)

    # Raw joinable daemon thread respects ignore_daemon_threads=True when supported.
    start_joinable: Any = getattr(_thread, "start_joinable_thread", None)
    if start_joinable is not None:

        async def _try_raw_daemon() -> list[str]:
            from earful.scripted.clock import VirtualTimeLoop

            loop = asyncio.get_running_loop()
            assert isinstance(loop, VirtualTimeLoop)
            handle = start_joinable(lambda: None, daemon=True)
            handle.join()
            return loop.left()

        left = run_virtual(_try_raw_daemon, seed=1, ignore_daemon_threads=True)
        assert not left


def test_escape_hints_dist_packages_and_non_tool_post() -> None:
    assert not is_application_path(Path("/usr/lib/python3/dist-packages/pkg/mod.py"))
    hint_non_tool = _http_route("POST", "https://auth.example.com/oauth/token", write=False)
    assert "intent=" not in hint_non_tool
    assert '"POST"' in hint_non_tool
    hint_tool = _http_route("POST", "https://api.example.com/orders", write=True)
    assert 'intent="intent"' in hint_tool


def test_http_route_validation_normalization_and_secret_redaction() -> None:
    with pytest.raises(ValueError, match=r"\?query"):
        check_http_routes([HttpRoute("GET", "https://api.example.com/items?id=1")])
    with pytest.raises(ValueError, match="repeats path parameter"):
        check_http_routes([HttpRoute("GET", "https://api.example.com/{id}/sub/{id}")])

    assert (
        _normalize_url("HTTPS://API.Example.COM:443/v1/books") == "https://api.example.com/v1/books"
    )
    assert (
        _normalize_url("HTTP://Localhost:80/api?x=1", include_query=True)
        == "http://localhost/api?x=1"
    )
    redacted = _redact_url("https://api.example.com/v1?api_key=sk-secret&page=2&token=abc")
    assert "sk-secret" not in redacted
    assert "abc" not in redacted
    assert "page=2" in redacted
    assert "api_key=[REDACTED]" in redacted


def test_realtime_server_dynamic_turn_detection_and_sync_items_order() -> None:
    ledger = Ledger(lambda: 0)
    history = RealtimeHistory(ledger)
    history.upsert_item(
        {"id": "a", "type": "message", "role": "user", "text": "one", "speeches": [0]}
    )
    history.upsert_item({"id": "c", "type": "message", "role": "assistant", "text": "three"})
    # Interleave new item "b" between existing "a" and "c" — caller order must be preserved.
    history.sync_items(
        [
            {"id": "a", "type": "message", "role": "user", "text": "one"},
            {"id": "b", "type": "message", "role": "user", "text": "two"},
            {"id": "c", "type": "message", "role": "assistant", "text": "three"},
        ]
    )
    assert [it["id"] for it in history.items()] == ["a", "b", "c"]
    assert history.items()[0]["speeches"] == [0]

    # Dynamic set_turn_detection updates schedule.last_us and server_vad silence_us.
    async def _check_td() -> None:
        origin = WorldOrigin(ledger)
        server = ScriptedRealtimeServer(
            ledger,
            lambda _items: Reply("Ok."),
            [],
            [UserSpeech(0.5, 1.0, "Hello and")],
            origin,
        )
        t_before = server.schedule.last_us
        server.set_turn_detection(TurnDetectionSpec("semantic_vad", eagerness="low"))
        assert server.schedule.last_us > t_before
        server.set_turn_detection(TurnDetectionSpec("server_vad", silence_us=200_000))
        assert server.schedule.last_us == 1_200_000

    asyncio.run(_check_td())


def test_openai_chat_sanitization_sse_hardening_and_cassette_typo_claims(monkeypatch) -> None:
    # Orphaned tool call gets synthetic cancelled tool output; empty assistant message omitted.
    msgs = _messages(
        [
            {"type": "message", "role": "user", "text": "Book"},
            {"type": "message", "role": "assistant", "text": ""},
            {"type": "function_call", "call_id": "c1", "name": "book", "arguments": "{}"},
            {"type": "message", "role": "user", "text": "Never mind"},
        ]
    )
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "user"]
    assert msgs[2]["tool_call_id"] == "c1"
    assert msgs[2]["content"] == "[cancelled]"

    # SSE tolerates error: null, delta: null, missing tool_calls index, and empty arguments.
    lines = [
        b'data: {"error": null, "choices": [{"delta": null}]}\n',
        (
            b'data: {"choices": [{"delta": {"tool_calls": '
            b'[{"function": {"name": "ping", "arguments": ""}}]}, '
            b'"finish_reason": "tool_calls"}]}\n'
        ),
        b"data: [DONE]\n",
    ]
    text, calls, _ = _stream(lines, 0.0)
    assert text == ""
    assert len(calls) == 1 and calls[0].name == "ping" and calls[0].arguments == "{}"

    # Local endpoint allowed without OPENAI_API_KEY, preserves query string, sets User-Agent.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    captured: list[urllib.request.Request] = []

    class _FakeResp(io.BytesIO):
        headers = type("H", (), {"get_content_type": lambda self: "application/json"})()

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: object) -> None:
            pass

    def _fake_urlopen(req: urllib.request.Request, timeout: float = 30.0) -> _FakeResp:
        captured.append(req)
        return _FakeResp(b'{"choices":[{"message":{"content":"Hi","tool_calls":[]}}]}')

    monkeypatch.setattr("earful.scripted.openai_chat.urlopen", _fake_urlopen)
    comp = openai_chat_completer(
        "gpt-4o-mini", base_url="http://localhost:11434/v1?api-version=2024-06-01"
    )
    reply = comp([{"type": "message", "role": "user", "text": "hi"}])
    assert reply.text == "Hi"
    assert (
        captured[0].full_url == "http://localhost:11434/v1/chat/completions?api-version=2024-06-01"
    )
    assert "Authorization" not in captured[0].headers
    assert captured[0].headers.get("User-agent", "").startswith("earful/")

    # Cassette claims normalize typographic quotes/dashes/ellipses.
    claimed = _claims(
        [],
        Reply("You\u2019re \u201cbooked\u201d \u2014 confirmed\u2026"),
        {"book": ["you're booked"]},
    )
    assert len(claimed.claims) == 1 and claimed.claims[0].intent == "book"

    # CassetteRecorder preserves host proxy and real provider key inside completer.
    with patches.scope():
        patches.setitem(os.environ, "HTTPS_PROXY", "http://corp-proxy:8080")
        patches.setitem(os.environ, "OPENAI_API_KEY", "sk-real-key")
        seen_env: dict[str, str | None] = {}

        def _completer(_items: list[dict[str, Any]]) -> Reply:
            seen_env["proxy"] = os.environ.get("HTTPS_PROXY")
            seen_env["key"] = os.environ.get("OPENAI_API_KEY")
            return Reply("ok")

        rec = CassetteRecorder(_completer)
        with VirtualEnv():
            assert os.environ.get("OPENAI_API_KEY") == "sk-earful-virtual"
            assert "HTTPS_PROXY" not in os.environ
            rec([])
        assert seen_env == {"proxy": "http://corp-proxy:8080", "key": "sk-real-key"}


def test_file_target_package_aware_placeholder_constraints_and_service_standin(
    tmp_path: Path,
) -> None:
    # Package-aware FileTarget imports canonical dotted module without putting pkg dir on sys.path.
    src_root = tmp_path / "src"
    pkg_dir = src_root / "my_demo_pkg"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "helper.py").write_text("VALUE = 7\n", encoding="utf-8")
    agent_file = pkg_dir / "agent.py"
    agent_file.write_text(
        "from .helper import VALUE\n\nasync def bot(runner_args):\n    return VALUE\n",
        encoding="utf-8",
    )
    try:
        ft = FileTarget.read(f"{agent_file}:bot")
        assert ft is not None
        assert ft.module_name == "my_demo_pkg.agent"
        assert ft.package_root == src_root.resolve()
        assert entrypoint_kind(ft.target) == "pipecat-ai"
        imp = ft.imports(tmp_path / "tests")
        assert any("from my_demo_pkg.agent import bot" in line for line in imp)
        assert not any("_load_target" in line for line in imp)
    finally:
        for mod_name in list(sys.modules):
            if mod_name == "my_demo_pkg" or mod_name.startswith("my_demo_pkg."):
                sys.modules.pop(mod_name, None)

    # placeholder honors minimum, exclusiveMinimum, maximum, exclusiveMaximum, minLength.
    assert placeholder({"type": "integer", "minimum": 5}, {}) == 5
    assert placeholder({"type": "integer", "exclusiveMinimum": 5}, {}) == 6
    assert placeholder({"type": "integer", "maximum": 0}, {}) == 0
    assert placeholder({"type": "integer", "exclusiveMaximum": 0}, {}) == -1
    assert len(placeholder({"type": "string", "minLength": 12}, {})) >= 12
    assert any('tool_succeeded("book")' in line for line in model_lines("book", {}))

    # service_standin does not pop *args on a class method.
    class _Svc:
        async def write(*args: Any) -> str:
            return "real"

    called_args: list[dict[str, Any]] = []
    ledger = Ledger(lambda: 0)
    ledger.append("harness", "run.start", case="t", seed=0)
    from earful.core.backend import EffectBackend, _backend

    def _record_payload(args: dict[str, Any]) -> dict[str, Any]:
        called_args.append(args)
        return {"ok": True}

    backend = EffectBackend(ledger)
    eff = Effect("book", target=(_Svc, "write"), payload=_record_payload)
    tok = _backend.set(backend)
    try:
        with patches.scope():
            install_effect_targets({"t": eff})
            res = asyncio.run(_Svc().write("a", "b"))
    finally:
        _backend.reset(tok)
    assert res == "R1"
    assert "args" in called_args[0]
