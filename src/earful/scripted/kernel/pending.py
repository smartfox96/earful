"""The application's own work still running when a run ends: its tasks and its timers."""

from __future__ import annotations

import asyncio
import functools
import sysconfig
from pathlib import Path
from types import TracebackType
from typing import Any

_EARFUL = Path(__file__).resolve().parents[2]
# Code in these is the framework's, Earful's or Python's, never the application's.
_NOT_THE_APPLICATION = tuple(
    {
        Path(sysconfig.get_paths()[name]).resolve()
        for name in ("stdlib", "platstdlib", "purelib", "platlib")
    }
    | {_EARFUL}
)
_PACKAGE_DIRS = frozenset({"site-packages", "dist-packages"})


@functools.lru_cache(maxsize=256)
def _is_application_file(filename: str) -> bool:
    if filename.startswith("<"):
        return False
    where = Path(filename).resolve()
    if any(where.is_relative_to(root) for root in _NOT_THE_APPLICATION):
        return False
    return not (_PACKAGE_DIRS & set(where.parts))


def is_application_code(code: Any) -> bool:
    """Whether ``code`` (a Python code object) belongs to application code."""
    filename = getattr(code, "co_filename", None)
    if not isinstance(filename, str):
        return False
    return _is_application_file(filename)


def error_location(tb: TracebackType | None) -> tuple[str | None, bool]:
    """``(where, is_earful_own)`` for an exception traceback.

    ``is_earful_own`` is true only when the innermost frame belongs to Earful itself.
    Otherwise ``where`` names the deepest application frame if one exists, else the
    innermost frame's function, file, and line.
    """
    innermost: tuple[Any, int] | None = None
    app: str | None = None
    cur = tb
    while cur is not None:
        code = cur.tb_frame.f_code
        innermost = (code, cur.tb_lineno)
        if is_application_code(code):
            app = getattr(code, "co_qualname", code.co_name)
        cur = cur.tb_next
    if innermost is None:
        return None, False
    code, lineno = innermost
    filename = getattr(code, "co_filename", "")
    resolved = Path(filename).resolve() if filename and not filename.startswith("<") else None
    is_earful = resolved is not None and resolved.is_relative_to(_EARFUL)
    if app is not None and not is_earful:
        return app, False
    qual = getattr(code, "co_qualname", code.co_name)
    where = f"{qual} ({Path(filename).name}, line {lineno})" if filename else qual
    return where, is_earful


def raised_in(tb: TracebackType | None) -> str | None:
    """The deepest application code location in an exception's traceback, if any."""
    found: str | None = None
    while tb is not None:
        code = tb.tb_frame.f_code
        if is_application_code(code):
            found = getattr(code, "co_qualname", code.co_name)
        tb = tb.tb_next
    return found


def _code(callback: Any) -> Any:
    while isinstance(callback, functools.partial):
        callback = callback.func
    callback = getattr(callback, "__func__", callback)
    return getattr(callback, "__code__", None)


def is_application_callback(callback: Any) -> bool:
    """Whether ``callback`` is defined in application code."""
    return is_application_code(_code(callback))


def left_running(loop: asyncio.AbstractEventLoop) -> list[str]:
    """The application's tasks and timers that have not finished, by name."""
    current = asyncio.current_task()
    names = []
    for task in asyncio.all_tasks(loop):
        coro = task.get_coro()
        if (
            task is not current
            and not task.done()
            and is_application_code(getattr(coro, "cr_code", None))
        ):
            names.append(f"task {getattr(coro, '__qualname__', type(coro).__name__)}")
    for timer in getattr(loop, "_scheduled", ()):
        callback = getattr(timer, "_callback", None)
        if not timer.cancelled() and is_application_code(_code(callback)):
            names.append(f"timer {getattr(callback, '__qualname__', type(callback).__name__)}")
    return sorted(names)
