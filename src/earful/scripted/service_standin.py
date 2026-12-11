"""Replace an async service callable for the lifetime of a run."""

from __future__ import annotations

import importlib
import inspect
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from types import ModuleType
from typing import Any

from ..core.backend import Effect
from ..core.search import CaseRefused
from . import patches
from .entropy import _is_user_module

_active: ContextVar[Effect | None] = ContextVar("earful_effect_target", default=None)


@contextmanager
def effect_target(declared: Effect | None) -> Iterator[None]:
    """Identify the tool's declaration when multiple tools share a target."""
    token = _active.set(declared)
    try:
        yield
    finally:
        _active.reset(token)


def _resolve(target: tuple[Any, str] | str) -> tuple[Any, str]:
    if isinstance(target, tuple):
        return target
    module, qualified = target.split(":", 1)
    *parents, name = qualified.split(".")
    owner: Any = importlib.import_module(module)
    for parent in parents:
        owner = getattr(owner, parent)
    return owner, name


def _patch(owner: Any, name: str, effects: list[Effect]) -> None:
    original = getattr(owner, name)
    descriptor: type | None = None
    receiver: str | None = None
    if isinstance(owner, type):
        raw = inspect.getattr_static(owner, name)
        if isinstance(raw, (classmethod, staticmethod)):
            descriptor, original = type(raw), raw.__func__
    if not inspect.iscoroutinefunction(original):
        raise TypeError("the target must be an async callable")
    signature = inspect.signature(original)
    if isinstance(owner, type) and descriptor is not staticmethod:
        first_param = next(iter(signature.parameters.values()), None)
        if first_param is not None and first_param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            receiver = first_param.name

    @wraps(original)
    async def replaced(*args: Any, **kwargs: Any) -> Any:
        active = _active.get()
        declared = next((effect for effect in effects if effect is active), None)
        if declared is None:
            if len(effects) != 1:
                return await original(*args, **kwargs)
            declared = effects[0]
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        arguments = dict(bound.arguments)
        if receiver is not None:
            arguments.pop(receiver, None)
        return await declared.make(arguments)

    patches.setattr(owner, name, descriptor(replaced) if descriptor else replaced)
    if isinstance(owner, ModuleType):
        for mod_name, mod in list(sys.modules.items()):
            if not _is_user_module(mod_name, mod) or mod is owner:
                continue
            assert mod is not None
            for attr, value in list(vars(mod).items()):
                if value is original:
                    patches.setattr(mod, attr, replaced)


def install_effect_targets(effects: dict[str, Effect]) -> None:
    targets: dict[tuple[int, str], tuple[Any, list[Effect]]] = {}
    for tool, declared in effects.items():
        if declared.target is None:
            continue
        try:
            owner, name = _resolve(declared.target)
        except (ImportError, AttributeError) as exc:
            raise CaseRefused(f"effect target for {tool!r} cannot be resolved: {exc}") from exc
        group: list[Effect]
        _, group = targets.setdefault((id(owner), name), (owner, []))
        group.append(declared)
    for (_, name), (owner, declarations) in targets.items():
        try:
            _patch(owner, name, declarations)
        except (AttributeError, TypeError, ValueError) as exc:
            raise CaseRefused(f"effect target {name!r} cannot be installed: {exc}") from exc
