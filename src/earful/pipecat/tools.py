"""Record registered function calls and their callbacks at the application boundary."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import FunctionCallParams

from ..core.backend import Effect, current_tool
from ..core.ledger import Ledger, json_value, without_addresses
from ..core.witnessing import witness
from ..scripted import patches
from ..scripted.discovery import observe
from ..scripted.service_standin import effect_target
from . import seams


def normalize_tool_list(holder: Any) -> Any:
    """Install a public ToolsSchema for a list of standard handlers."""
    tools = holder.tools
    if (
        isinstance(tools, list)
        and tools
        and all(isinstance(tool, FunctionSchema) or callable(tool) for tool in tools)
    ):
        tools = ToolsSchema(tools)
        patches.setattr(holder, "tools", tools)
    return tools


class ToolWitness:
    """Records each call of a function the application registered, as the LiveKit
    adapter's witness does. A Pipecat tool reports through a callback, which may come
    before the handler returns: the result is recorded when the framework is told."""

    def __init__(self, ledger: Ledger, effects: dict[str, Effect]) -> None:
        self._effects = effects
        self._ledger = ledger
        self._invocations = 0
        self._wrapped: dict[tuple[int, bool], tuple[Any, Any]] = {}
        self._originals: dict[int, Any] = {}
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

        handler = self.original(handler)
        key = id(handler), direct
        if key in self._wrapped:
            return self._wrapped[key][1]

        @wraps(handler)
        async def witnessed(params: FunctionCallParams, **arguments: Any) -> None:
            await self._call(params, lambda told: handler(told, **arguments))

        @wraps(handler)
        async def witnessed_handler(params: FunctionCallParams) -> None:
            await self._call(params, handler)

        wrapped = witnessed if direct else witnessed_handler
        self._wrapped[key] = handler, wrapped
        self._originals[id(wrapped)] = handler
        return wrapped

    def original(self, handler: Any) -> Any:
        return self._originals.get(id(handler), handler)

    def publish(self, names: set[str], advertised: Any = None) -> None:
        self.names = names
        self.seen_names.update(names)
        if collect := observe.get():
            collect(names, advertised)

    def advertised(self, tools: Any) -> dict[str, Any]:
        """Witness schema handlers before Pipecat syncs the advertised tools."""
        if not isinstance(tools, ToolsSchema):
            return {}
        handlers = {}
        for wrapper in tools.direct_functions:
            handlers[wrapper.name] = self.original(wrapper.function)
            wrapped = self.wrap(wrapper.function, direct=True)
            if wrapped is not wrapper.function:
                patches.setattr(wrapper, "function", wrapped)
        for schema in seams.schema_handlers(tools):
            handlers.setdefault(schema.name, self.original(schema.handler))
            wrapped = self.wrap(schema.handler)
            if wrapped is not schema.handler:
                # FunctionSchema.handler is read-only. Replace the schema in the public list.
                patches.replace(
                    tools.standard_tools,
                    schema,
                    FunctionSchema(
                        schema.name,
                        schema.description,
                        schema.properties,
                        schema.required,
                        handler=wrapped,
                    ),
                )
        return handlers

    async def _call(
        self, params: FunctionCallParams, run: Callable[[FunctionCallParams], Awaitable[Any]]
    ) -> None:
        self._invocations += 1
        tool = self._invocations
        self._tool_called(tool, params)
        report = params.result_callback
        told = False
        arguments = dict(params.arguments)
        declared = self._effects.get(params.function_name)
        receipt: str | None = None

        async def callback(result: Any, *, properties: Any = None) -> None:
            nonlocal told
            if not told and (properties is None or properties.is_final):
                if receipt is not None and declared is not None and declared.result is not None:
                    result = declared.result(receipt, arguments)
                told = True
                self._tool_returned(tool, params.function_name, result, properties)
            await report(result, properties=properties)

        token = current_tool.set(tool)
        self._running[tool] = params.function_name
        try:
            if declared is None or declared.target is not None:
                with effect_target(declared):
                    await run(dataclasses.replace(params, result_callback=callback))
            elif declared.run_body:
                receipt = await declared.write(arguments)
                await run(dataclasses.replace(params, result_callback=callback))
            else:
                await callback(await declared.make(arguments))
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
