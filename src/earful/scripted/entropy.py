"""Deterministic virtual datetime, uuid, and secrets patching across loaded modules."""

from __future__ import annotations

import builtins
import contextlib
import datetime
import random
import secrets
import sys
import uuid
from collections.abc import Callable, Iterator
from types import ModuleType
from typing import Any
from unittest import mock

_REAL_DATE = datetime.date
_REAL_DATETIME = datetime.datetime
_REAL_UUID4 = uuid.uuid4
_REAL_CHOICE = secrets.choice
_REAL_TOKEN_BYTES = secrets.token_bytes
_REAL_TOKEN_HEX = secrets.token_hex

_STDLIB_TOP = frozenset(sys.stdlib_module_names) | {"builtins", "__main__"}
_ACTIVE_NOW: Callable[[], float | None] | None = None
_ACTIVE_RNG: random.Random | None = None


# Pydantic resolves previously annotated stdlib types by identity. Give its schema
# generator the same calendar when it first imports datetime and on subsequent runs.
_SCHEMA_GENERATOR = "pydantic._internal._generate_schema"
_SCHEMA_CALENDAR = ModuleType("datetime")
vars(_SCHEMA_CALENDAR).update(vars(datetime))


@contextlib.contextmanager
def _schema_calendar() -> Iterator[None]:
    generator = sys.modules.get(_SCHEMA_GENERATOR)
    if generator is not None:
        with mock.patch.object(generator, "datetime", _SCHEMA_CALENDAR):
            yield
        return

    original_import = builtins.__import__

    def load(
        name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0
    ) -> Any:
        if name == "datetime" and globals and globals.get("__name__") == _SCHEMA_GENERATOR:
            return _SCHEMA_CALENDAR
        return original_import(name, globals, locals, fromlist, level)

    try:
        with mock.patch.object(builtins, "__import__", load):
            yield
    finally:
        generator = sys.modules.get(_SCHEMA_GENERATOR)
        if generator is not None and vars(generator).get("datetime") is _SCHEMA_CALENDAR:
            vars(generator)["datetime"] = datetime


class _DatetimeMeta(type):
    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, _REAL_DATETIME)

    def __subclasscheck__(cls, subclass: type) -> bool:
        return issubclass(subclass, _REAL_DATETIME)


class _VirtualDatetime(_REAL_DATETIME, metaclass=_DatetimeMeta):
    """``datetime.datetime`` backed by the virtual clock while active."""

    @classmethod
    def now(cls, tz: datetime.tzinfo | None = None) -> Any:
        ts = _ACTIVE_NOW() if _ACTIVE_NOW is not None else None
        if ts is None:
            return _REAL_DATETIME.now(tz=tz)
        return _REAL_DATETIME.fromtimestamp(ts, tz=tz)

    @classmethod
    def utcnow(cls) -> Any:
        ts = _ACTIVE_NOW() if _ACTIVE_NOW is not None else None
        if ts is None:
            return _REAL_DATETIME.now(datetime.timezone.utc).replace(tzinfo=None)
        return _REAL_DATETIME.fromtimestamp(ts, tz=datetime.timezone.utc).replace(tzinfo=None)

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
        return handler(_REAL_DATETIME)


class _DateMeta(type):
    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, _REAL_DATE)

    def __subclasscheck__(cls, subclass: type) -> bool:
        return issubclass(subclass, _REAL_DATE)


class _VirtualDate(_REAL_DATE, metaclass=_DateMeta):
    @classmethod
    def today(cls) -> Any:
        ts = _ACTIVE_NOW() if _ACTIVE_NOW is not None else None
        if ts is None:
            return _REAL_DATE.today()
        return _REAL_DATETIME.fromtimestamp(ts, tz=datetime.timezone.utc).date()

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
        return handler(_REAL_DATE)


def _virtual_uuid4() -> uuid.UUID:
    if _ACTIVE_RNG is None:
        return _REAL_UUID4()
    return uuid.UUID(int=_ACTIVE_RNG.getrandbits(128), version=4)


def _virtual_choice(seq: Any) -> Any:
    if _ACTIVE_RNG is None:
        return _REAL_CHOICE(seq)
    return _ACTIVE_RNG.choice(seq)


def _virtual_token_bytes(nbytes: int | None = None) -> bytes:
    if _ACTIVE_RNG is None:
        return _REAL_TOKEN_BYTES(nbytes)
    return _ACTIVE_RNG.randbytes(32 if nbytes is None else nbytes)


def _virtual_token_hex(nbytes: int | None = None) -> str:
    if _ACTIVE_RNG is None:
        return _REAL_TOKEN_HEX(nbytes)
    return _virtual_token_bytes(nbytes).hex()


def _is_user_module(name: str, mod: ModuleType | None) -> bool:
    if mod is None or not isinstance(mod, ModuleType):
        return False
    top = name.split(".")[0]
    if top in _STDLIB_TOP and name != "__main__":
        return False
    return top != "earful" and not top.startswith("_")


def _rebind_module_globals(
    stack: contextlib.ExitStack,
    replacements: list[tuple[object, object]],
) -> None:
    for name, mod in list(sys.modules.items()):
        if not _is_user_module(name, mod):
            continue
        assert mod is not None
        for attr, value in list(vars(mod).items()):
            for real, virtual in replacements:
                if value is real:
                    stack.enter_context(mock.patch.object(mod, attr, virtual))
                    break


def _restore_newly_imported(
    before: set[str],
    replacements: list[tuple[object, object]],
) -> None:
    """Restore direct imports bound in modules first imported while virtual patching was active."""
    for name in list(sys.modules):
        if name in before:
            continue
        mod = sys.modules.get(name)
        if not _is_user_module(name, mod):
            continue
        assert mod is not None
        ns = vars(mod)
        for attr, value in list(ns.items()):
            for real, virtual in replacements:
                if value is virtual:
                    ns[attr] = real
                    break


@contextlib.contextmanager
def patch_entropy(
    now_fn: Callable[[], float | None],
    *,
    seed: int | None = None,
    patch_datetime: bool = True,
) -> Iterator[None]:
    """Patch wall dates and times, and seeded UUIDs and secrets, including direct imports."""
    global _ACTIVE_NOW, _ACTIVE_RNG
    prev_now, prev_rng = _ACTIVE_NOW, _ACTIVE_RNG
    if patch_datetime:
        _ACTIVE_NOW = now_fn
    _ACTIVE_RNG = random.Random(seed) if seed is not None else None
    replacements: list[tuple[object, object]] = (
        [(_REAL_DATETIME, _VirtualDatetime), (_REAL_DATE, _VirtualDate)] if patch_datetime else []
    )
    if seed is not None:
        replacements.extend(
            [
                (_REAL_UUID4, _virtual_uuid4),
                (_REAL_CHOICE, _virtual_choice),
                (_REAL_TOKEN_BYTES, _virtual_token_bytes),
                (_REAL_TOKEN_HEX, _virtual_token_hex),
            ]
        )
    before_modules = set(sys.modules)
    try:
        with contextlib.ExitStack() as stack:
            if patch_datetime:
                stack.enter_context(_schema_calendar())
                stack.enter_context(mock.patch.object(datetime, "datetime", _VirtualDatetime))
                stack.enter_context(mock.patch.object(datetime, "date", _VirtualDate))
            if seed is not None:
                stack.enter_context(mock.patch.object(uuid, "uuid4", _virtual_uuid4))
                stack.enter_context(mock.patch.object(secrets, "choice", _virtual_choice))
                stack.enter_context(mock.patch.object(secrets, "token_bytes", _virtual_token_bytes))
                stack.enter_context(mock.patch.object(secrets, "token_hex", _virtual_token_hex))
            if replacements:
                _rebind_module_globals(stack, replacements)
            yield
    finally:
        if replacements:
            _restore_newly_imported(before_modules, replacements)
        _ACTIVE_NOW, _ACTIVE_RNG = prev_now, prev_rng


__all__ = ["patch_entropy"]
