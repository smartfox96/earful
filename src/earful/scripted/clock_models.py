"""Pydantic model default_factory wall-clock patching for virtual runs."""

from __future__ import annotations

import contextlib
import sys
import weakref
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import patches

if TYPE_CHECKING:
    from pydantic import BaseModel


@dataclass
class ClockPatchReport:
    """What the patch covers in this process. Recorded in the run manifest."""

    # Model fields whose default captured a real clock, now read from the virtual one.
    model_fields: list[str] = field(default_factory=list)
    # Such fields that could not be patched. A run with any is not valid evidence.
    unpatched: list[str] = field(default_factory=list)
    otel_patched: bool = False


def _to_plain(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain(v) for v in obj]
    return obj


def _model_node(schema: dict[str, Any]) -> dict[str, Any]:
    node = schema
    while node.get("type") != "model":
        node = node["schema"]
    return node


_PATCHED: dict[type[BaseModel], tuple[Any, Any]] = {}
_LOOKED_AT: weakref.WeakSet[type[BaseModel]] = weakref.WeakSet()
_REPORT = ClockPatchReport()


def _models() -> Iterator[type[BaseModel]]:
    from pydantic import BaseModel

    seen: set[type[BaseModel]] = set()
    stack: list[type[BaseModel]] = [BaseModel]
    while stack:
        for model in stack.pop().__subclasses__():
            if model not in seen:
                seen.add(model)
                stack.append(model)
                yield model


def _patch_new_models(virtual_for: dict[Any, Callable[[], Any]]) -> None:
    # A field with default_factory=time.time holds the real function: patching time.time misses it.
    if sys.modules.get("pydantic") is None:
        return  # no model exists before pydantic is imported
    from pydantic_core import SchemaValidator

    unpatched = []
    for model in _models():
        if model in _LOOKED_AT:
            continue
        fields = {
            name: virtual_for[info.default_factory]
            for name, info in model.model_fields.items()
            if info.default_factory in virtual_for
        }
        names = [f"{model.__module__}.{model.__qualname__}.{name}" for name in fields]
        if fields:
            try:
                # A model whose build pydantic deferred has no validator to replace yet.
                if not model.__pydantic_complete__:
                    model.model_rebuild()
                schema = _to_plain(model.__pydantic_core_schema__)
                node = _model_node(schema)
                for name, factory in fields.items():
                    node["schema"]["fields"][name]["schema"]["default_factory"] = factory
                patched = SchemaValidator(schema, node.get("config"), _use_prebuilt=False)
            except Exception:  # noqa: BLE001  (whatever the reason, the field reads a real clock)
                unpatched += names
                continue  # looked at again on the next run, in case it can be built then
            _PATCHED[model] = (patched, model.__pydantic_validator__)
            _REPORT.model_fields = sorted([*_REPORT.model_fields, *names])
        _LOOKED_AT.add(model)
    _REPORT.unpatched = sorted(unpatched)


def patch_report() -> ClockPatchReport:
    """What the patch covers in this process, as of the last run that was started."""
    return _REPORT


def _point_factories(
    own: patches.Patches, model: type[BaseModel], virtual_for: dict[Any, Callable[[], Any]]
) -> None:
    # model_construct builds a default from the field itself, without the validator.
    seen: set[int] = set()
    for mapping in (model.__pydantic_fields__, model.model_fields):
        for info in mapping.values():
            if id(info) not in seen and info.default_factory in virtual_for:
                seen.add(id(info))
                own.setattr(info, "default_factory", virtual_for[info.default_factory])


@contextlib.contextmanager
def patched_model_clocks(virtual_for: dict[Any, Callable[[], Any]]) -> Iterator[None]:
    _patch_new_models(virtual_for)
    own = patches.Patches()
    try:
        for model, (patched, _original) in _PATCHED.items():
            own.setattr(model, "__pydantic_validator__", patched)
            _point_factories(own, model, virtual_for)
        yield
    finally:
        own.undo()


def refresh_models(virtual_for: dict[Any, Callable[[], Any]]) -> list[str]:
    """Patch any Pydantic models imported lazily during startup and return unpatched fields."""
    before = set(_PATCHED)
    _patch_new_models(virtual_for)
    for model in _PATCHED.keys() - before:
        patched, _original = _PATCHED[model]
        patches.setattr(model, "__pydantic_validator__", patched)
        seen: set[int] = set()
        for mapping in (model.__pydantic_fields__, model.model_fields):
            for info in mapping.values():
                if id(info) not in seen and info.default_factory in virtual_for:
                    seen.add(id(info))
                    patches.setattr(info, "default_factory", virtual_for[info.default_factory])
    return list(_REPORT.unpatched)
