"""The live OpenAI-compatible Chat Completions client used during recording."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from importlib.metadata import PackageNotFoundError, version
from time import perf_counter
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .model import Policy, Reply, ToolCall
from .parties.model import offered_tool_options, offered_tools


def _user_agent() -> str:
    try:
        return f"earful/{version('earful')}"
    except PackageNotFoundError:
        return "earful/0"


def _messages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw: list[dict[str, Any]] = []
    for i, item in enumerate(items, 1):
        kind = item.get("type")
        if kind == "message" and item.get("role") in {"user", "assistant", "system", "developer"}:
            raw.append({"role": item["role"], "content": item.get("text") or ""})
        elif kind == "function_call":
            if not raw or raw[-1]["role"] != "assistant":
                raw.append({"role": "assistant", "content": None})
            call = {
                "type": "function",
                "id": item.get("call_id") or f"call-{i}",
                "function": {"name": item["name"], "arguments": item.get("arguments") or "{}"},
            }
            raw[-1]["tool_calls"] = [*raw[-1].get("tool_calls", []), call]
        elif kind == "function_call_output" and item.get("call_id"):
            raw.append(
                {
                    "role": "tool",
                    "tool_call_id": item["call_id"],
                    "content": item.get("output") or "",
                }
            )
    # Sanitize orphaned tool_calls (e.g. barge-in cancelled tool calls) and empty assistant turns.
    sanitized: list[dict[str, Any]] = []
    idx = 0
    while idx < len(raw):
        msg = raw[idx]
        if msg["role"] == "assistant":
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls and not msg.get("content"):
                idx += 1
                continue
            sanitized.append(msg)
            idx += 1
            if tool_calls:
                expected = [tc["id"] for tc in tool_calls]
                expected_set = set(expected)
                seen_ids: set[str] = set()
                while idx < len(raw) and raw[idx]["role"] == "tool":
                    cid = raw[idx]["tool_call_id"]
                    if cid in expected_set and cid not in seen_ids:
                        sanitized.append(raw[idx])
                        seen_ids.add(cid)
                    idx += 1
                for cid in expected:
                    if cid not in seen_ids:
                        sanitized.append(
                            {"role": "tool", "tool_call_id": cid, "content": "[cancelled]"}
                        )
        elif msg["role"] == "tool":
            # Orphan tool message with no immediately preceding assistant tool_calls.
            idx += 1
        else:
            sanitized.append(msg)
            idx += 1
    return sanitized


def _stream(lines: Iterable[bytes], start: float) -> tuple[str, tuple[ToolCall, ...], float]:
    text: list[str] = []
    tools: dict[int, dict[str, str]] = {}
    first: float | None = None
    finished = False
    for line in lines:
        prefix, _, payload = line.partition(b":")
        if prefix != b"data":
            continue
        payload = payload.strip()
        if payload == b"[DONE]":
            finished = True
            break
        chunk = json.loads(payload)
        if err := chunk.get("error"):
            detail = err.get("message") if isinstance(err, dict) else err
            raise ValueError(f"the model returned an error while recording the cassette: {detail}")
        for choice in chunk.get("choices") or ():
            delta = choice.get("delta") or {}
            if delta.get("content"):
                text.append(delta["content"])
            for part in delta.get("tool_calls") or ():
                function = part.get("function") or {}
                idx = int(part.get("index") or 0)
                tool = tools.setdefault(idx, {"name": "", "arguments": ""})
                for key in tool:
                    tool[key] += function.get(key) or ""
            if first is None and (text or tools):
                first = perf_counter() - start
            finished |= choice.get("finish_reason") is not None
    if not finished:
        raise ValueError("the model stream ended before the reply was complete")
    return (
        "".join(text),
        tuple(
            ToolCall(name=tools[index]["name"], arguments=tools[index]["arguments"] or "{}")
            for index in sorted(tools)
        ),
        perf_counter() - start if first is None else first,
    )


def _http_detail(exc: HTTPError, *, api_key: str = "") -> str:
    detail: str | None = None
    try:
        with exc:
            msg = json.loads(exc.read())["error"]["message"]
        if isinstance(msg, str) and msg.strip():
            detail = msg
    except (ValueError, KeyError, TypeError, OSError):
        pass
    text = detail if detail is not None else (exc.reason or str(exc))
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    return text


def openai_chat_completer(
    model: str = "gpt-4o-mini",
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> Policy:
    """Build a live recorder against a Chat Completions endpoint."""
    raw_url = base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
    custom_url = base_url is not None or bool(os.environ.get("OPENAI_BASE_URL"))
    key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
    parts = urlsplit(raw_url)
    is_local = (parts.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
    if not key and not (is_local or custom_url):
        raise ValueError("recording needs an API key; set OPENAI_API_KEY or pass api_key")
    endpoint_path = parts.path.rstrip("/") + "/chat/completions"
    endpoint = urlunsplit((parts.scheme, parts.netloc, endpoint_path, parts.query, ""))

    def complete(items: list[dict[str, Any]]) -> Reply:
        data: dict[str, Any] = {"model": model, "messages": _messages(items), "stream": True}
        tools = offered_tools.get()
        if tools:
            data["tools"] = tools
            data.update(offered_tool_options.get() or {})
        headers = {
            "Content-Type": "application/json",
            "User-Agent": _user_agent(),
        }
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = Request(endpoint, data=json.dumps(data).encode(), headers=headers)
        start = perf_counter()
        try:
            response = urlopen(request, timeout=timeout)
        except HTTPError as exc:
            detail = _http_detail(exc, api_key=key)
            raise ValueError(f"chat completion HTTP {exc.code}: {detail}") from exc
        with response:
            if response.headers.get_content_type() == "text/event-stream":
                text, calls, first = _stream(response, start)
            else:
                document = json.load(response)
                try:
                    message = document["choices"][0]["message"]
                except (KeyError, IndexError, TypeError) as exc:
                    raise ValueError("the model returned no chat completion") from exc
                text = message.get("content") or ""
                calls = tuple(
                    ToolCall(
                        t["function"]["name"],
                        t["function"].get("arguments") or "{}",
                    )
                    for t in message.get("tool_calls") or ()
                )
                first = perf_counter() - start
        duration = max(0.0, round(perf_counter() - start, 6))
        return Reply(text, calls, min(duration, max(0.0, round(first, 6))), duration)

    return complete
