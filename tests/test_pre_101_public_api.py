"""Regression tests for Workstream 6 public exports, typing surface, and Effect headers."""

from __future__ import annotations

import inspect
from collections.abc import Sequence

import earful
from earful import pytest_plugin
from earful.core.backend import Effect
from earful.scripted.case import Case
from earful.scripted.header import declarations
from earful.scripted.model import Reply
from earful.scripted.world import Turn, UserSpeech


def test_top_level_exports_include_typed_result_and_fixture_types() -> None:
    for name in ("Bundle", "Comparison", "CrossCheck", "Earful", "Plan"):
        assert name in earful.__all__
        assert getattr(earful, name) is not None
    assert "Earful" in pytest_plugin.__all__
    assert earful.Earful is pytest_plugin.Earful


def test_case_sequence_annotations_are_covariant() -> None:
    hints = Case.__annotations__
    assert "Sequence[" in hints["speeches"]
    assert "Sequence[" in hints["allow_app_errors"]

    turns: list[Turn] = [Turn("Hello there.")]
    speeches: list[UserSpeech] = [UserSpeech(start=0.5, end=1.5, transcript="Hello there.")]
    allow: list[str] = ["ValueError"]

    def _takes_seq(items: Sequence[UserSpeech | Turn]) -> int:
        return len(items)

    assert _takes_seq(turns) == 1
    assert _takes_seq(speeches) == 1
    case = Case(name="covariant", speeches=turns, policy=lambda _: Reply(), allow_app_errors=allow)
    assert len(case.speeches) == 1


def test_header_serializes_tuple_effect_target_as_plain_json_string() -> None:
    import json

    class _Service:
        async def write(self, item: str) -> str:
            return item

    case = Case(
        name="tuple-target",
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="go")],
        policy=lambda _: Reply(),
    )
    decl = declarations(
        case,
        witnessed=("save",),
        effects={"save": Effect("save-item", target=(_Service, "write"))},
    )
    encoded = json.dumps(decl)
    assert "_Service.write" in encoded
    (eff,) = decl["effects"]
    assert eff["replaces_body"] is False
    assert isinstance(eff["target"], str)


def test_adapter_exports_and_decorator_signatures() -> None:
    import importlib

    for mod_name in ("earful.livekit", "earful.pipecat"):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        for name in ("Bundle", "Comparison", "CrossCheck", "Plan"):
            assert name in mod.__all__
            assert getattr(mod, name) is getattr(earful, name)

    try:
        lk_tools = importlib.import_module("earful.livekit.tools")
    except ImportError:
        return
    effect_tool = lk_tools.effect_tool
    witnessed = lk_tools.witnessed

    @witnessed
    async def sample(order: str, count: int = 1) -> str:
        return f"{order}:{count}"

    @effect_tool("save")
    async def sample_effect(order: str) -> str:
        return order

    assert list(inspect.signature(sample).parameters)[:2] == ["order", "count"]
    assert list(inspect.signature(sample_effect).parameters)[:1] == ["order"]
