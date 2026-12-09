"""The JSON Schema validator of Earful's formats."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from jsonschema import Draft202012Validator, ValidationError, validators

# Objects found valid against a reference while checked_once is open.
_VALID: ContextVar[set[tuple[int, str]] | None] = ContextVar("earful_valid", default=None)
_REF = Draft202012Validator.VALIDATORS["$ref"]


def _strict_end_anchor(pattern: str) -> str:
    """Replace unescaped end-of-string ``$`` with ``\\Z`` so trailing newlines do not match."""
    out: list[str] = []
    in_class = False
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            out.append(pattern[i : i + 2])
            i += 2
            continue
        if ch == "[" and not in_class:
            in_class = True
        elif ch == "]" and in_class:
            in_class = False
        elif ch == "$" and not in_class:
            out.append(r"\Z")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _pattern(validator: Any, patrn: str, instance: Any, schema: dict[str, Any]) -> Iterator[Any]:
    if not validator.is_type(instance, "string"):
        return
    if not re.search(_strict_end_anchor(patrn), instance):
        yield ValidationError(f"{instance!r} does not match {patrn!r}")


def _ref_once(validator: Any, ref: str, instance: Any, schema: dict[str, Any]) -> Iterator[Any]:
    """``$ref``, checking an object only once against the same reference."""
    seen = _VALID.get()
    if seen is None or not isinstance(instance, dict):
        yield from _REF(validator, ref, instance, schema)
        return
    key = (id(schema), repr(instance))  # repr keeps 1, 1.0 and True apart, as the schema does
    if key in seen:
        return
    errors = list(_REF(validator, ref, instance, schema))
    if not errors:
        seen.add(key)
    yield from errors


IntegerValidator = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator,
    validators={"$ref": _ref_once, "pattern": _pattern},
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", lambda _, n: type(n) is int),
)


@contextmanager
def checked_once() -> Iterator[None]:
    """Within the block an object found valid against a reference is not checked again."""
    # A ledger's model requests each repeat the context of the one before.
    token = _VALID.set(set())
    try:
        yield
    finally:
        _VALID.reset(token)
