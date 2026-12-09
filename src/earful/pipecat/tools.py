"""Record registered function calls and their callbacks at the application boundary."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.services.llm_service import FunctionCallParams

from ..core.backend import Effect, current_tool
from ..core.ledger import Ledger, json_value, without_addresses
from ..core.witnessing import witness
from ..scripted import patches
from ..scripted.discovery import observe
from . import seams


class ToolWitness:
    """Records each call of a function the application registered, as the LiveKit
    adapter's witness does. A Pipecat tool reports through a callback, which may come
    before the handler returns: the result is recorded when the framework is told."""

    def __init__(self, ledger: Ledger, effects: dict[str, Effect]) -> None:
        self._effects = effects
        self._ledger = ledger
        self._invocations = 0
        self._running: dict[int, str] = {}
        self.exceptions: list[Exception] = []
        self.refusal: str | None = None
        self.names: set[str] = set()
        self.seen_names: set[str] = set()
        self.cancelled_call_ids: set[str] = set()
        self.failed_call_ids: set[str] = set()

    def running(self) -> list[str]:
        """The names of the functions still running, in the order they were called."""
        return [self._running[tool] for tool in sorted(self._running)]

    def wrap(self, handler: Callable[..., Any], *, direct: bool = False) -> Any:
        """``handler`` with its calls recorded. A direct function also takes its arguments
        by name; a registered handler takes the call's parameters alone."""

        @wraps(handler)
        async def witnessed(params: FunctionCallParams, **arguments: Any) -> None:
            await self._call(params, lambda told: handler(told, **arguments))

        @wraps(handler)
        async def witnessed_handler(params: FunctionCallParams) -> None:
            await self._call(params, handler)

        return witnessed if direct else witnessed_handler

    async def _call(
        self, params: FunctionCallParams, run: Callable[[FunctionCallParams], Awaitable[Any]]
    ) -> None:
        self._invocations += 1
        tool = self._invocations
        self._tool_called(tool, params)
        report = params.result_callback
        told = False

        async def callback(result: Any, *, properties: Any = None) -> None:
            nonlocal told
            if not told and (properties is None or properties.is_final):
                told = True
                self._tool_returned(tool, params.function_name, result, properties)
            await report(result, properties=properties)

        token = current_tool.set(tool)
        self._running[tool] = params.function_name
        try:
            declared = self._effects.get(params.function_name)
            if declared is None:
                await run(dataclasses.replace(params, result_callback=callback))
            else:
                await callback(await declared.make(dict(params.arguments)))
        except asyncio.CancelledError:
            if not told:
                self.cancelled_call_ids.add(params.tool_call_id)
                self._tool_cancelled(tool, params.function_name)
            raise
        except SystemExit as exc:
            self.refusal = f"tool {params.function_name!r} called sys.exit({exc.code!r})"
            raise asyncio.CancelledError(self.refusal) from exc
        except Exception as exc:
            self.exceptions.append(exc)
            if told:
                raise
            self.failed_call_ids.add(params.tool_call_id)
            self._tool_raised(tool, params.function_name, exc)
            raise
        finally:
            self._running.pop(tool, None)
            current_tool.reset(token)

    @witness
    def _tool_called(self, tool: int, params: FunctionCallParams) -> None:
        self._ledger.append(
            "world",
            "tool.called",
            tool=tool,
            name=params.function_name,
            call_id=params.tool_call_id,
            arguments=json_value(dict(params.arguments)),
        )

    @witness
    def _tool_returned(self, tool: int, name: str, result: Any, properties: Any) -> None:
        if result is None:
            text: str | None = "COMPLETED"
        else:
            try:
                text = json.dumps(result, ensure_ascii=False)
            except TypeError:
                text = None
        self._ledger.append(
            "world",
            "tool.returned",
            tool=tool,
            name=name,
            output=json_value(result),
            text=text,
            expects_reply=seams.tool_expects_reply(result, properties),
        )

    @witness
    def _tool_cancelled(self, tool: int, name: str) -> None:
        self._ledger.append("world", "tool.cancelled", tool=tool, name=name)

    @witness
    def _tool_raised(self, tool: int, name: str, exc: Exception) -> None:
        self._ledger.append(
            "world",
            "tool.raised",
            tool=tool,
            name=name,
            error=type(exc).__name__,
            message=without_addresses(str(exc)),
            expects_reply=True,
        )


def witness_service_tools(
    service: Any,
    witness: ToolWitness,
    witnessed: list[object],
    *,
    advertised: Any = None,
    explicit: dict[str, Any] | None = None,
) -> set[str]:
    """Wrap every application-registered function on ``service`` with ``witness``.
    Returns the set of registered tool names (with ``"*"`` for catch-all handlers)."""
    functions, cancel = seams.registered(service), seams.cancel_tools(service)
    if advertised is not None:
        if explicit is not None:
            explicit.clear()
            explicit.update({name: item.handler for name, item in functions.items() if name})
        seams.sync_handlers(service, advertised)
    for name, item in functions.items():
        if name in cancel or item.handler in witnessed:
            continue  # Pipecat's own tool, or one already wrapped
        if isinstance(item.handler, DirectFunctionWrapper):
            patches.wrap(item.handler, "function", lambda fn: witness.wrap(fn, direct=True))
            witnessed.append(item.handler)
        else:
            patches.wrap(item, "handler", witness.wrap)
            witnessed.append(item.handler)
    names = {name or "*" for name in functions if name not in cancel}
    if collect := observe.get():
        collect(names, advertised)
    witness.names = names
    witness.seen_names.update(names)
    return names
