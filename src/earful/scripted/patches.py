"""The one way Earful changes an object it did not create. Each change is recorded on a
scope, which undoes its changes in reverse order when it closes, whether the code inside
returned or raised. A run opens a scope on its exit stack; the module-level functions
record on the innermost open scope, and raise when none is open.

An undo puts back only what still holds Earful's value: what the application itself changed
during the run stays as the application left it, as it would in a deployment."""

from __future__ import annotations

import builtins
import contextlib
import inspect
from collections.abc import Callable, Iterator, MutableMapping, MutableSequence
from contextvars import ContextVar
from types import TracebackType
from typing import Any, final

_open: ContextVar[Patches | None] = ContextVar("earful_patches", default=None)


def _is_data_descriptor(owner: type, name: str) -> bool:
    return hasattr(type(inspect.getattr_static(owner, name, None)), "__set__")


_ABSENT = object()


def _put_back_attribute(obj: object, name: str, value: Any, previous: Any) -> None:
    """Put back ``obj.name`` unless it is no longer ``value``: the application changed it."""
    if vars(obj).get(name, _ABSENT) is not value:
        return
    if previous is _ABSENT:
        builtins.delattr(obj, name)
    else:
        builtins.setattr(obj, name, previous)


def _put_back_item(
    container: MutableMapping[Any, Any], key: Any, value: Any, previous: Any
) -> None:
    """Put back ``container[key]`` unless it no longer holds ``value``. A mapping such as
    ``os.environ`` gives a new string on each read, so an equal one is the same."""
    held = container.get(key, _ABSENT)
    if held is not value and held != value:
        return
    if previous is _ABSENT:
        del container[key]
    else:
        container[key] = previous


def _restore_deleted_item(container: MutableMapping[Any, Any], key: Any, previous: Any) -> None:
    """Put back ``container[key]`` after ``delitem``, unless a new value was stored since."""
    if key not in container:
        container[key] = previous


def _index(items: MutableSequence[Any], item: Any) -> int | None:
    return next((n for n, one in enumerate(items) if one is item), None)


@final
class Patches:
    """A scope of changes to foreign objects, each with the step that undoes it."""

    def __init__(self) -> None:
        self._undo: list[Callable[[], None]] = []
        self._token: Any = None
        self.closed = False

    def __enter__(self) -> Patches:
        self._token = _open.set(self)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        _open.reset(self._token)
        self.undo()

    def undo(self) -> None:
        """Undo every change, the last first, and take no more. A step that raises does not
        stop the others; the first error is raised once all have run."""
        self.closed = True
        failed: Exception | None = None
        while self._undo:
            try:
                self._undo.pop()()
            except Exception as exc:  # noqa: BLE001 - raised below, after the rest
                failed = failed or exc
        if failed is not None:
            raise failed

    def after(self, undo: Callable[[], None]) -> None:
        """Run ``undo`` when the scope closes: for a change only a framework API reverses."""
        if self.closed:
            raise RuntimeError("Earful changed an object after the run that owned it ended")
        self._undo.append(undo)

    def setattr(self, obj: object, name: str, value: Any) -> None:
        """``obj.name = value``. An attribute ``obj`` did not hold itself (a method, a class
        attribute) is deleted again, so that the class's shows through."""
        held = vars(obj) if hasattr(obj, "__dict__") else {}
        if not isinstance(obj, type) and _is_data_descriptor(type(obj), name):
            previous = getattr(obj, name)
            self.after(lambda: builtins.setattr(obj, name, previous))
        elif name in held:
            previous = held[name]
            self.after(lambda: _put_back_attribute(obj, name, value, previous))
        else:
            self.after(lambda: _put_back_attribute(obj, name, value, _ABSENT))
        builtins.setattr(obj, name, value)

    def wrap(self, obj: object, name: str, make: Callable[[Any], Any]) -> Any:
        """Replace the callable ``obj.name`` with ``make(original)``; returns the original."""
        original = getattr(obj, name)
        self.setattr(obj, name, make(original))
        return original

    def keep(self, obj: object, *names: str) -> None:
        """Put back the attributes ``names`` of ``obj`` as they are now: for state a framework
        method is about to change."""
        previous = {name: getattr(obj, name) for name in names}

        def restore() -> None:
            for name, value in previous.items():
                builtins.setattr(obj, name, value)

        self.after(restore)

    def setitem(self, container: MutableMapping[Any, Any], key: Any, value: Any) -> None:
        """``container[key] = value``; a key that was absent is removed again."""
        previous = container.get(key, _ABSENT)
        self.after(lambda: _put_back_item(container, key, value, previous))
        container[key] = value

    def delitem(self, container: MutableMapping[Any, Any], key: Any) -> None:
        """``del container[key]`` when present; restored on exit unless set again since."""
        if key not in container:
            return
        previous = container[key]
        self.after(lambda: _restore_deleted_item(container, key, previous))
        del container[key]

    def replace_items(self, items: MutableSequence[Any], new: list[Any]) -> None:
        """Put each item of ``new`` in place of the item at its place in the list, which
        must be as long; each is put back where it still is."""
        for old, one in zip(list(items), new):
            if one is not old:
                self.replace(items, old, one)

    def replace(self, items: MutableSequence[Any], old: Any, new: Any) -> None:
        """Put ``new`` where ``old`` is in a list. ``old`` must be there."""

        def put_back() -> None:
            if (at := _index(items, new)) is not None:
                items[at] = old

        index = _index(items, old)
        if index is None:
            raise ValueError("the item to replace is not in the list")
        self.after(put_back)
        items[index] = new

    def insert(self, items: MutableSequence[Any], index: int, item: Any) -> None:
        """``items.insert(index, item)``."""

        def remove() -> None:
            if (at := _index(items, item)) is not None:
                del items[at]

        self.after(remove)
        items.insert(index, item)


def scope() -> Patches:
    """A new scope: ``with patches.scope():`` undoes every change made inside it."""
    return Patches()


def current() -> Patches:
    """The innermost open scope. Raises ``RuntimeError`` outside every scope, where nothing
    would undo a change."""
    found = _open.get()
    if found is None or found.closed:
        raise RuntimeError(
            "Earful changed an object it did not create outside a run, where nothing undoes it"
        )
    return found


@contextlib.contextmanager
def attribute(obj: object, name: str, value: Any) -> Iterator[None]:
    """``obj.name = value`` for a ``with`` block alone."""
    own = Patches()
    own.setattr(obj, name, value)
    try:
        yield
    finally:
        own.undo()


def setattr(obj: object, name: str, value: Any) -> None:
    current().setattr(obj, name, value)


def wrap(obj: object, name: str, make: Callable[[Any], Any]) -> Any:
    return current().wrap(obj, name, make)


def keep(obj: object, *names: str) -> None:
    current().keep(obj, *names)


def after(undo: Callable[[], None]) -> None:
    current().after(undo)


def setitem(container: MutableMapping[Any, Any], key: Any, value: Any) -> None:
    current().setitem(container, key, value)


def delitem(container: MutableMapping[Any, Any], key: Any) -> None:
    current().delitem(container, key)


def replace_items(items: MutableSequence[Any], new: list[Any]) -> None:
    current().replace_items(items, new)


def replace(items: MutableSequence[Any], old: Any, new: Any) -> None:
    current().replace(items, old, new)


def insert(items: MutableSequence[Any], index: int, item: Any) -> None:
    current().insert(items, index, item)


__all__ = [
    "Patches",
    "after",
    "attribute",
    "current",
    "delitem",
    "insert",
    "keep",
    "replace",
    "replace_items",
    "scope",
    "setattr",
    "setitem",
    "wrap",
]
