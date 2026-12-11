"""Record the public tool registrations made while an entrypoint runs."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from functools import wraps
from typing import Any

from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import LLMService

from ...core.search import CaseRefused
from ...scripted import patches


def builtin_tool_names(service: Any) -> set[str]:
    adapter = getattr(service, "get_llm_adapter", None)
    return set(adapter().builtin_tools) if adapter is not None else set()


@dataclass(frozen=True)
class _Registration:
    name: str | None
    handler: Any
    direct: bool
    options: dict[str, Any]

    def replay(self, service: LLMService, handler: Any) -> None:
        if self.direct:
            service.register_direct_function(handler, **self.options)
        else:
            service.register_function(self.name, handler, **self.options)

    def unregister(self, service: LLMService) -> None:
        if self.direct:
            service.unregister_direct_function(self.handler)
        else:
            service.unregister_function(self.name)


class Registrations:
    """One entrypoint's registrations, including changes to its realtime service."""

    def __init__(self) -> None:
        self.records: dict[LLMService, dict[str | None, _Registration]] = {}
        self.listeners: dict[LLMService, tuple[Callable[..., Any], Callable[[], None]]] = {}

    def tools(self, service: LLMService, advertised: Any) -> dict[str | None, _Registration]:
        if service in self.records:
            return self.records[service]

        # An entrypoint can close over a service built before the tap started.
        # This compatibility path may disappear if Pipecat moves the registry.
        old = vars(service).get("_functions")
        builtins = builtin_tool_names(service)
        if old is None:
            schemas = advertised.standard_tools if isinstance(advertised, ToolsSchema) else []
            if any(t.name not in builtins and service.has_function(t.name) for t in schemas):
                raise CaseRefused(
                    "construct LLMService inside the entrypoint so Earful can witness "
                    "register_function() calls"
                )
            return {}

        tools = {}
        for name, item in old.items():
            if name in builtins or item.auto_registered:
                continue
            handler = item.handler
            direct = isinstance(handler, DirectFunctionWrapper)
            options = {
                "cancel_on_interruption": item.cancel_on_interruption,
                "timeout_secs": item.timeout_secs,
            }
            if not direct:
                options["cancellable_by_llm"] = item.cancellable_by_llm
            tools[name] = _Registration(
                name, handler.function if direct else handler, direct, options
            )
        return tools

    def names(self, service: LLMService) -> set[str]:
        return {
            name or "*" for name in self.records[service] if name not in builtin_tool_names(service)
        }

    def copy(self, source: LLMService, target: LLMService, advertised: Any = None) -> None:
        for item in self.tools(source, advertised).values():
            if item.name not in builtin_tool_names(source):
                item.replay(target, item.handler)

    def witness(
        self,
        service: LLMService,
        advertised: Any,
        wrap: Callable[..., Any],
        changed: Callable[[], None],
    ) -> None:
        tracked = service in self.records
        initial = self.tools(service, advertised).copy()
        builtin = builtin_tool_names(service)

        def restore() -> None:
            self.listeners.pop(service, None)
            known = initial.keys() | builtin_tool_names(service)
            for name, item in list(self.records[service].items()):
                if name not in known:
                    with suppress(KeyError):
                        item.unregister(service)
            for item in initial.values():
                if item.name not in builtin:
                    item.replay(service, item.handler)
            if tracked:
                self.records[service] = initial.copy()
            else:
                del self.records[service]

        self.records[service] = initial.copy()
        patches.after(restore)
        for item in initial.values():
            if item.name not in builtin:
                item.replay(service, wrap(item.handler, direct=item.direct))
        self.records[service] = initial.copy()
        self.listeners[service] = (wrap, changed)


@contextmanager
def tap_llm_registrations(*ignored: LLMService) -> Iterator[Registrations]:
    tap = Registrations()
    created_here: set[int] = set()
    protected: set[int] = set()

    with ExitStack() as stack:

        def _protect_external(service: LLMService) -> None:
            sid = id(service)
            if sid in created_here or sid in protected:
                return
            funcs = vars(service).get("_functions")
            if isinstance(funcs, dict):
                protected.add(sid)
                stack.enter_context(patches.attribute(service, "_functions", dict(funcs)))

        def registration(method: Callable[..., Any], *, direct: bool) -> Callable[..., Any]:
            @wraps(method)
            def record(service: LLMService, *args: Any, **kwargs: Any) -> None:
                if service in ignored:
                    method(service, *args, **kwargs)
                    return
                _protect_external(service)
                # Capture positional and keyword spellings of the two public signatures.
                if direct:
                    handler = args[0] if args else kwargs.pop("handler")
                    name = DirectFunctionWrapper(handler).name
                else:
                    name = args[0] if args else kwargs.pop("function_name")
                    handler = args[1] if len(args) > 1 else kwargs.pop("handler")
                tools = tap.tools(service, None)
                listener = tap.listeners.get(service)
                original = handler
                if listener is not None and name not in builtin_tool_names(service):
                    handler = listener[0](handler, direct=direct)
                if direct:
                    method(service, handler, **kwargs)
                else:
                    method(service, name, handler, **kwargs)
                # During context sync, Pipecat may register a schema handler that
                # already carries the witness. That handler belongs to the tool set.
                if listener is None or handler is not original:
                    tools[name] = _Registration(name, original, direct, kwargs)
                    tap.records[service] = tools
                    if listener is not None:
                        listener[1]()

            return record

        def removal(method: Callable[..., Any], *, direct: bool) -> Callable[..., Any]:
            @wraps(method)
            def remove(service: LLMService, argument: Any = None, **kwargs: Any) -> None:
                if kwargs:
                    argument = kwargs["handler" if direct else "function_name"]
                if service in ignored:
                    method(service, argument)
                    return
                _protect_external(service)
                tools = tap.tools(service, None)
                method(service, argument)
                name = DirectFunctionWrapper(argument).name if direct else argument
                tools.pop(name, None)
                tap.records[service] = tools
                if listener := tap.listeners.get(service):
                    listener[1]()

            return remove

        original_init = LLMService.__init__

        @wraps(original_init)
        def initialize(service: LLMService, *args: Any, **kwargs: Any) -> None:
            created_here.add(id(service))
            tap.records[service] = {}
            original_init(service, *args, **kwargs)

        stack.enter_context(patches.attribute(LLMService, "__init__", initialize))
        for name, make in (
            ("register_function", registration),
            ("register_direct_function", registration),
            ("unregister_function", removal),
            ("unregister_direct_function", removal),
        ):
            wrapped = make(getattr(LLMService, name), direct="direct" in name)
            stack.enter_context(patches.attribute(LLMService, name, wrapped))
        yield tap
