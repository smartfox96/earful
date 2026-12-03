"""The live OpenAI-compatible Chat Completions client used during recording."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from time import perf_counter
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .model import Policy, Reply, ToolCall
from .parties.model import offered_tool_options, offered_tools


def _messages(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    for i, item in enumerate(items, 1):
        kind = item.get("type")
        if kind == "message" and item.get("role") in {"user", "assistant", "system", "developer"}:
            messages.append({"role": item["role"], "content": item.get("text") or ""})
        elif kind == "function_call":
            if not messages or messages[-1]["role"] != "assistant":
                messages.append({"role": "assistant", "content": None})
            messages[-1].setdefault("tool_calls", []).append(
                {
                    "type": "function",
                    "id": item.get("call_id") or f"call-{i}",
                    "function": {"name": item["name"], "arguments": item.get("arguments") or "{}"},
                }
            )
        elif kind == "function_call_output" and item.get("call_id"):
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": item["call_id"],
                    "content": item.get("output") or "",
                }
            )
    return messages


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
        if "error" in chunk:
            raise ValueError("the model returned an error while recording the cassette")
        for choice in chunk.get("choices", ()):
            delta = choice.get("delta", {})
            if delta.get("content"):
                text.append(delta["content"])
            for part in delta.get("tool_calls") or ():
                function = part.get("function") or {}
                tool = tools.setdefault(part["index"], {"name": "", "arguments": ""})
                for key in tool:
                    tool[key] += function.get(key) or ""
            if first is None and (text or tools):
                first = perf_counter() - start
            finished |= choice.get("finish_reason") is not None
    if not finished:
        raise ValueError("the model stream ended before the reply was complete")
    return (
        "".join(text),
        tuple(ToolCall(**tools[index]) for index in sorted(tools)),
        perf_counter() - start if first is None else first,
    )


def _http_detail(exc: HTTPError) -> str:
    try:
        with exc:
            detail = json.loads(exc.read())["error"]["message"]
        if isinstance(detail, str) and detail.strip():
            return detail
    except (ValueError, KeyError, TypeError, OSError):
        pass
    return exc.reason or str(exc)


def openai_chat_completer(
    model: str = "gpt-4o-mini",
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> Policy:
    """Build a live recorder against a Chat Completions endpoint."""
    key = api_key or os.environ.get("OPENAI_API_KEY")
    if not key:
        raise ValueError("recording needs an API key; set OPENAI_API_KEY or pass api_key")
    url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")

    def complete(items: list[dict[str, Any]]) -> Reply:
        data: dict[str, Any] = {"model": model, "messages": _messages(items), "stream": True}
        tools = offered_tools.get()
        if tools:
            data["tools"] = tools
            data.update(offered_tool_options.get() or {})
        request = Request(
            f"{url}/chat/completions",
            data=json.dumps(data).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        start = perf_counter()
        try:
            response = urlopen(request, timeout=timeout)
        except HTTPError as exc:
            detail = _http_detail(exc)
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
                    ToolCall(t["function"]["name"], t["function"]["arguments"])
                    for t in message.get("tool_calls") or ()
                )
                first = perf_counter() - start
        duration = max(0.0, round(perf_counter() - start, 6))
        return Reply(text, calls, min(duration, max(0.0, round(first, 6))), duration)

    return complete
