"""Tests for Piece 4: error marks, exit status, task/thread observation, and public validators."""

from __future__ import annotations

import math
import sys

import pytest

from earful import (
    BackendError,
    BackendTimeout,
    ContractFailure,
    expect,
)
from earful.cli import INTERNAL, REFUSED, main
from earful.core.backend import Effect
from earful.core.checker.policy import PolicyError
from earful.core.context_policy import ContextPolicy
from earful.core.errors import ERROR_MARKS, error_mark, mark, safe_str
from earful.core.schema import validate as validate_ledger
from earful.core.search import CaseRefused
from earful.core.temporal import Expectation
from earful.scripted.case import (
    Case,
    Delay,
    Fault,
    Intent,
    InvalidRun,
    WorkersUnavailable,
    check_case,
)
from earful.scripted.entrypoint import resolve_entrypoint
from earful.scripted.parties.user import Turn, UserSpeech
from earful.scripted.playbook import (
    NoRule,
    ScriptedModel,
    reply,
    tool_failed,
    tool_returned,
    tool_succeeded,
    user_ever_said,
    user_said,
)
from earful.scripted.timers import VirtualTimeStall


def test_intentional_earful_exceptions_carry_valid_marks():
    classes = [
        (CaseRefused("x"), "refused"),
        (PolicyError("x"), "refused"),
        (BackendError("x"), "backend_fault"),
        (BackendTimeout("x"), "backend_fault"),
        (NoRule("x"), "script_missing"),
        (ContractFailure("x"), "contract_failure"),
        (InvalidRun(["x"], None), "harness_limit"),
        (VirtualTimeStall("x"), "harness_limit"),
        (WorkersUnavailable("x"), "harness_limit"),
    ]
    for exc, expected in classes:
        assert expected in ERROR_MARKS
        assert error_mark(exc) == expected
    custom = RuntimeError("boom")
    assert error_mark(custom) is None
    assert error_mark(mark(custom, "provider_fault")) == "provider_fault"

    class BadStr(RuntimeError):
        def __str__(self) -> str:
            raise ValueError("cannot stringify")

    assert "BadStr" in safe_str(BadStr())


def test_cli_uncaught_exception_exits_4_and_keyboard_interrupt_exits_130(capsys, monkeypatch):
    from earful._cli import parser

    def explode(_args):
        raise ZeroDivisionError("internal defect")

    monkeypatch.setattr(parser, "_check", explode)
    status = main(["check", "does-not-matter.jsonl"])
    captured = capsys.readouterr()
    assert status == INTERNAL
    assert captured.out == ""
    assert "ZeroDivisionError: internal defect" in captured.err

    def interrupted(_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(parser, "_check", interrupted)
    status = main(["check", "does-not-matter.jsonl"])
    captured = capsys.readouterr()
    assert status == 130
    assert captured.err.strip() == "earful: interrupted"


def test_init_refuses_module_that_raises_on_import(capsys, tmp_path, monkeypatch):
    (tmp_path / "broken_init_mod.py").write_text('raise RuntimeError("init boom")\n')
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "broken_init_mod", raising=False)
    status = main(["init", "broken_init_mod:Agent"])
    captured = capsys.readouterr()
    assert status == REFUSED
    assert "RuntimeError: init boom" in captured.err
    assert "broken_init_mod.py, line 1" in captured.err
    assert len(captured.err.strip().splitlines()) == 1


def test_resolve_entrypoint_refuses_syntax_error_as_case_refused(tmp_path, monkeypatch):
    (tmp_path / "bad_syntax_entry.py").write_text("async def run(ctx:\n    pass\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "bad_syntax_entry", raising=False)
    with pytest.raises(CaseRefused, match="cannot import entrypoint"):
        resolve_entrypoint("bad_syntax_entry:run")


def test_playbook_rejects_uncalled_condition_factories_and_non_reply_answers():
    model = ScriptedModel()
    for factory in (user_said, user_ever_said, tool_returned, tool_succeeded, tool_failed):
        with pytest.raises(TypeError, match="condition factory"):
            model.when(factory, say="Hi.")
    with pytest.raises(TypeError, match="callable"):
        model.when("hello", say="Hi.")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Reply"):
        model.otherwise("plain text")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="Reply"):
        model.when(user_said("hi"), "plain text")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="strings"):
        user_said(123)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="strings"):
        user_ever_said(123)  # type: ignore[arg-type]
    assert model.when(user_said("hi"), reply("Hello.")).otherwise(say="Bye.") is not None


def test_public_parameter_validators_enumeration():
    def base() -> Case:
        return Case(
            name="demo",
            speeches=[UserSpeech(0.5, 1.5, "Hello.")],
            policy=ScriptedModel().otherwise(say="Hi."),
        )

    check_case(base())

    bad_cases: list[tuple[str, dict[str, object], str]] = [
        ("policy", {"policy": "not callable"}, "policy"),
        ("allow_daemon_threads", {"allow_daemon_threads": "yes"}, "allow_daemon_threads"),
        ("allow_app_errors", {"allow_app_errors": "RuntimeError"}, "allow_app_errors"),
        ("speeches_container", {"speeches": "Hello"}, "speeches"),
        ("speeches_elem", {"speeches": ["Hello"]}, "speeches"),
        ("intents_container", {"intents": "book"}, "intents"),
        ("intents_elem", {"intents": ["book"]}, "intents"),
        ("delays_elem", {"delays": [("llm.ttft", 1, 0.1)]}, "delays"),
        ("faults_elem", {"faults": ["backend.error"]}, "faults"),
        ("http_elem", {"http": ["https://api.example"]}, "http"),
        ("effects_val", {"effects": {"book": "not-effect"}}, "effects"),
        ("context_policy", {"context_policy": {"window": "all"}}, "context_policy"),
        ("seconds_per_letter", {"seconds_per_letter": -0.1}, "seconds_per_letter"),
        ("tts_ttfb", {"tts_ttfb": float("inf")}, "tts_ttfb"),
        ("tts_synthesis_rate", {"tts_synthesis_rate": 0.0}, "tts_synthesis_rate"),
        ("backend_mode", {"backend_mode": "idempotent"}, "backend mode"),
        ("intent_empty", {"intents": [Intent("")]}, "intent"),
        ("delay_negative", {"delays": [Delay("llm.ttft", 1, -0.5)]}, "delay"),
        ("fault_unknown", {"faults": [Fault("nope", 1)]}, "unknown fault"),
        ("hangup_negative", {"hangup": -1.0}, "hangup"),
    ]
    for label, overrides, expected in bad_cases:
        c = base()
        for attr, val in overrides.items():
            setattr(c, attr, val)
        with pytest.raises(ValueError, match=expected):
            check_case(c)
        assert label

    with pytest.raises(ValueError, match="gap"):
        Turn("Hi.", gap=-1.0)

    # Valid objects pass.
    ok = base()
    ok.effects = {"book": Effect("book")}
    ok.context_policy = ContextPolicy(handoff="fresh_allowed")
    check_case(ok)


def test_within_rejects_negative_infinite_and_nan_bounds():
    ev = expect.event("user.transcript_final")
    for bad in (-1.0, -0.001, math.inf, -math.inf, math.nan, True):
        with pytest.raises(ValueError):
            expect.within(bad, ev)
        with pytest.raises(ValueError):
            Expectation.from_json(
                {
                    "name": "bad",
                    "formula": {"op": "within", "bound_s": bad, "target": ev.to_json()},
                }
            )
    assert expect.within(0.0, ev).bound_us == 0  # type: ignore[attr-defined]


def test_ledger_schema_rejects_unknown_context_policy_keys():
    from pathlib import Path

    from earful.core.ledger import read_jsonl

    sample = Path(__file__).parent / "golden/lk-1.9.1.greeting.ledger.normalized.jsonl"
    events = read_jsonl(sample)
    events[0]["data"]["scenario"]["context_policy"] = {"fresh_on_handoff": True}
    errors = validate_ledger(events)
    assert any("fresh_on_handoff" in err or "Additional properties" in err for err in errors)
