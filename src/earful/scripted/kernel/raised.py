"""Exceptions escaping tasks, callbacks, hooks, and threads during one run."""

from __future__ import annotations

import asyncio
import inspect
import threading
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import wraps
from typing import Any
from weakref import WeakSet

from ...core.backend import current_tool
from ...core.errors import error_mark, safe_str
from ...core.ledger import Ledger, without_addresses
from .. import patches
from ..provider_errors import is_provider_error
from .pending import error_location


class Raised:
    """Records uncaught exceptions escaping tasks, callbacks, hooks, and threads."""

    def __init__(self, ledger: Ledger, errors: list[str], *, allow: Sequence[str] = ()) -> None:
        self._allow = tuple(allow)
        self._ledger, self._errors = ledger, errors
        self._seen: dict[int, tuple[BaseException, str, bool]] = {}
        self.tool_errors: Sequence[BaseException] = ()
        self.control: tuple[type[BaseException], ...] = ()

    def capture(self, exc: BaseException, where: str | None = None) -> bool:
        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
            return False
        if current_tool.get() is not None or isinstance(exc, self.control):
            return False
        if is_provider_error(exc) or any(exc is item for item in self.tool_errors):
            return False
        tb_where, is_earful = error_location(exc.__traceback__)
        location = where or tb_where
        if location is None:
            return False
        self._seen.setdefault(id(exc), (exc, location, is_earful))
        return True

    def _is_allowed(self, where: str, error: str, line: str) -> bool:
        return any(
            pattern == error or pattern == f"{where}:{error}" or pattern in line
            for pattern in self._allow
        )

    def flush(self) -> None:
        observations: list[tuple[str, str, str, str | None, bool]] = []
        for exc, where, is_earful in self._seen.values():
            if not any(exc is item for item in self.tool_errors):
                observations.append(
                    (
                        where,
                        type(exc).__name__,
                        without_addresses(safe_str(exc)),
                        error_mark(exc),
                        is_earful,
                    )
                )
        for where, error, message, mark_kind, is_earful in sorted(
            observations, key=lambda row: (row[0], row[1], row[2], row[3] or "")
        ):
            extra = {"mark": mark_kind} if mark_kind is not None else {}
            self._ledger.append(
                "application", "app.raised", where=where, error=error, message=message, **extra
            )
            if mark_kind is None and is_earful:
                line = f"internal error in Earful ({error} in {where}): {message}"
                if line not in self._errors:
                    self._errors.append(line)
            else:
                line = f"an error during the run ({error} in {where}): {message}"
                if not self._is_allowed(where, error, line) and line not in self._errors:
                    self._errors.append(line)
        self._seen.clear()

    def wrap(
        self, fn: Callable[..., Any], where: str | None = None, *, stream: bool = False
    ) -> Any:
        async def awaited(value: Any) -> Any:
            try:
                result = await value
            except Exception as exc:
                self.capture(exc, where)
                raise
            return output(result)

        async def iterate(value: AsyncIterable[Any]) -> AsyncIterator[Any]:
            try:
                async for part in value:
                    yield part
            except Exception as exc:
                self.capture(exc, where)
                raise
            finally:
                if hasattr(value, "aclose"):
                    await value.aclose()

        def output(value: Any) -> Any:
            if stream and isinstance(value, AsyncIterable):
                return iterate(value)
            if stream and inspect.isawaitable(value):
                return awaited(value)
            return value

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def coroutine(*args: Any, **kwargs: Any) -> Any:
                return await awaited(fn(*args, **kwargs))

            return coroutine

        @wraps(fn)
        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return output(fn(*args, **kwargs))
            except Exception as exc:
                self.capture(exc, where)
                raise

        return call

    @contextmanager
    def on_loop(self, loop: asyncio.AbstractEventLoop) -> Iterator[None]:
        factory = loop.get_task_factory()
        previous = loop.get_exception_handler()
        prev_thread_hook = threading.excepthook
        tasks: WeakSet[asyncio.Future[Any]] = WeakSet()
        tool_tasks: WeakSet[asyncio.Future[Any]] = WeakSet()

        def create(owner: Any, coro: Any, **kwargs: Any) -> Any:
            task = (
                factory(owner, coro, **kwargs)
                if factory is not None
                else asyncio.Task(coro, loop=owner, **kwargs)
            )
            if current_tool.get() is not None:
                tool_tasks.add(task)
            else:
                tasks.add(task)
            return task

        def escaped(owner: asyncio.AbstractEventLoop, details: dict[str, Any]) -> None:
            exc = details.get("exception")
            context = getattr(details.get("handle"), "_context", None)
            in_tool = context is not None and context.get(current_tool) is not None
            if (
                isinstance(exc, BaseException)
                and not in_tool
                and details.get("future") not in tool_tasks
            ):
                self.capture(exc)
            if previous is not None:
                previous(owner, details)
            else:
                owner.default_exception_handler(details)

        def thread_escaped(args: threading.ExceptHookArgs) -> None:
            exc = args.exc_value
            if exc is not None:
                name = args.thread.name if args.thread is not None else "thread"
                if self.capture(exc, where=f"thread {name}"):
                    return
            prev_thread_hook(args)

        loop.set_task_factory(create)
        loop.set_exception_handler(escaped)
        with patches.attribute(threading, "excepthook", thread_escaped):
            try:
                yield
            finally:
                loop.set_task_factory(factory)
                loop.set_exception_handler(previous)
                for task in list(tasks):
                    if (
                        task.done()
                        and not task.cancelled()
                        and getattr(task, "_log_traceback", False)
                    ):
                        exc = task.exception()
                        if exc is not None:
                            self.capture(exc)
                self.flush()
