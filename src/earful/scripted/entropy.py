"""Deterministic virtual datetime, uuid, secrets, urandom, and random patching."""

from __future__ import annotations

import builtins
import contextlib
import datetime
import os
import random
import secrets
import sys
import uuid
from collections.abc import Callable, Iterator
from types import ModuleType
from typing import Any

from . import patches

_REAL_DATE = datetime.date
_REAL_DATETIME = datetime.datetime
_REAL_UUID4 = uuid.uuid4
_REAL_CHOICE = secrets.choice
_REAL_TOKEN_BYTES = secrets.token_bytes
_REAL_TOKEN_HEX = secrets.token_hex
_REAL_URANDOM = os.urandom
_REAL_RANDOM_SEED = random.Random.seed

_STDLIB_TOP = frozenset(sys.stdlib_module_names) | {"builtins"}
_ACTIVE_NOW: Callable[[], float | None] | None = None
_ACTIVE_RNG: random.Random | None = None
_URANDOM_RNG: random.Random | None = None
_SEED_RNG: random.Random | None = None


# Pydantic resolves previously annotated stdlib types by identity. Give its schema
# generator the same calendar when it first imports datetime and on subsequent runs.
_SCHEMA_GENERATOR = "pydantic._internal._generate_schema"
_SCHEMA_CALENDAR = ModuleType("datetime")
vars(_SCHEMA_CALENDAR).update(vars(datetime))


@contextlib.contextmanager
def _schema_calendar() -> Iterator[None]:
    generator = sys.modules.get(_SCHEMA_GENERATOR)
    if generator is not None:
        with patches.attribute(generator, "datetime", _SCHEMA_CALENDAR):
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
        with patches.attribute(builtins, "__import__", load):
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
            current = datetime.datetime
            return (_REAL_DATETIME if current is _VirtualDatetime else current).now(tz=tz)
        if tz is None:
            return _REAL_DATETIME.fromtimestamp(ts, tz=datetime.timezone.utc).replace(tzinfo=None)
        return _REAL_DATETIME.fromtimestamp(ts, tz=tz)

    @classmethod
    def utcnow(cls) -> Any:
        ts = _ACTIVE_NOW() if _ACTIVE_NOW is not None else None
        if ts is None:
            current = datetime.datetime
            if current is not _VirtualDatetime:
                return current.now(datetime.timezone.utc).replace(tzinfo=None)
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
            current = datetime.date
            return (_REAL_DATE if current is _VirtualDate else current).today()
        return _REAL_DATETIME.fromtimestamp(ts, tz=datetime.timezone.utc).date()

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
        return handler(_REAL_DATE)


def _virtual_uuid4() -> uuid.UUID:
    if _ACTIVE_RNG is None:
        current = uuid.uuid4
        return _REAL_UUID4() if current is _virtual_uuid4 else current()
    return uuid.UUID(int=_ACTIVE_RNG.getrandbits(128), version=4)


def _virtual_choice(seq: Any) -> Any:
    if _ACTIVE_RNG is None:
        current = secrets.choice
        return _REAL_CHOICE(seq) if current is _virtual_choice else current(seq)
    return _ACTIVE_RNG.choice(seq)


def _virtual_token_bytes(nbytes: int | None = None) -> bytes:
    if _ACTIVE_RNG is None:
        current = secrets.token_bytes
        return _REAL_TOKEN_BYTES(nbytes) if current is _virtual_token_bytes else current(nbytes)
    return _ACTIVE_RNG.randbytes(32 if nbytes is None else nbytes)


def _virtual_token_hex(nbytes: int | None = None) -> str:
    if _ACTIVE_RNG is None:
        current = secrets.token_hex
        return _REAL_TOKEN_HEX(nbytes) if current is _virtual_token_hex else current(nbytes)
    return _virtual_token_bytes(nbytes).hex()


def _virtual_urandom(size: int) -> bytes:
    if _URANDOM_RNG is None:
        current = os.urandom
        return _REAL_URANDOM(size) if current is _virtual_urandom else current(size)
    if not isinstance(size, int):
        raise TypeError(f"'size' must be int, not {type(size).__name__}")
    if size < 0:
        raise ValueError("negative argument not allowed")
    return _URANDOM_RNG.randbytes(size)


def _virtual_random_seed(self: random.Random, a: Any = None, version: int = 2) -> None:
    if (
        a is None
        and _SEED_RNG is not None
        and self is not _ACTIVE_RNG
        and self is not _URANDOM_RNG
        and self is not _SEED_RNG
    ):
        a = _SEED_RNG.getrandbits(128)
    _REAL_RANDOM_SEED(self, a, version)


def _is_user_module(name: str, mod: ModuleType | None) -> bool:
    if not isinstance(mod, ModuleType):
        return False
    if name == "__main__":
        return True
    top = name.split(".")[0]
    return top not in _STDLIB_TOP and top != "earful"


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
                    stack.enter_context(patches.attribute(mod, attr, virtual))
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
    """Patch wall dates/times and seed entropy sources, including direct imports."""
    global _ACTIVE_NOW, _ACTIVE_RNG, _URANDOM_RNG, _SEED_RNG
    prev_now = _ACTIVE_NOW
    prev_rng, prev_urandom, prev_seed = _ACTIVE_RNG, _URANDOM_RNG, _SEED_RNG
    prev_global_random = random.getstate() if seed is not None else None
    if patch_datetime:
        _ACTIVE_NOW = now_fn
    if seed is not None:
        _ACTIVE_RNG = random.Random(seed)
        _URANDOM_RNG = random.Random(f"{seed}:urandom")
        _SEED_RNG = random.Random(f"{seed}:seed")
        random.seed(seed)
    else:
        _ACTIVE_RNG = _URANDOM_RNG = _SEED_RNG = None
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
                (_REAL_URANDOM, _virtual_urandom),
            ]
        )
    before_modules = set(sys.modules)
    try:
        with contextlib.ExitStack() as stack:
            if patch_datetime:
                stack.enter_context(_schema_calendar())
                stack.enter_context(patches.attribute(datetime, "datetime", _VirtualDatetime))
                stack.enter_context(patches.attribute(datetime, "date", _VirtualDate))
            if seed is not None:
                stack.enter_context(patches.attribute(uuid, "uuid4", _virtual_uuid4))
                stack.enter_context(patches.attribute(secrets, "choice", _virtual_choice))
                stack.enter_context(patches.attribute(secrets, "token_bytes", _virtual_token_bytes))
                stack.enter_context(patches.attribute(secrets, "token_hex", _virtual_token_hex))
                stack.enter_context(patches.attribute(os, "urandom", _virtual_urandom))
                if hasattr(random, "_urandom"):
                    stack.enter_context(patches.attribute(random, "_urandom", _virtual_urandom))
                stack.enter_context(patches.attribute(random.Random, "seed", _virtual_random_seed))
            if replacements:
                _rebind_module_globals(stack, replacements)
            yield
    finally:
        if replacements:
            _restore_newly_imported(before_modules, replacements)
        _ACTIVE_NOW = prev_now
        _ACTIVE_RNG, _URANDOM_RNG, _SEED_RNG = prev_rng, prev_urandom, prev_seed
        if prev_global_random is not None:
            random.setstate(prev_global_random)


__all__ = ["patch_entropy"]
