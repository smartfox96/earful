"""LiveKit session scope, realtime provider refusal by runtime observation, and release info."""

from __future__ import annotations

import importlib
import json
import sys

import pytest

pytest.importorskip("livekit.agents")

from earful.cli import OK, main
from earful.livekit import explore, run


@pytest.fixture
def application(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "session_app", raising=False)
    (tmp_path / "session_app.py").write_text(
        """
from livekit.agents import Agent, AgentSession as Session, llm
from earful.livekit import Case, ScriptedModel, UserSpeech


class Separate(Agent):
    def __init__(self):
        super().__init__(instructions="Hello")


class VoiceModel(llm.RealtimeModel):
    def __init__(self):
        pass


class OwnModel(Agent):
    def __init__(self):
        super().__init__(instructions="Hello", llm=VoiceModel())


async def realtime_entrypoint(ctx):
    await ctx.connect()
    session = Session(llm=VoiceModel())
    await session.start(agent=Separate(), room=ctx.room)


def realtime_case():
    return Case(
        name="realtime",
        entrypoint=realtime_entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Hello")],
        policy=ScriptedModel().otherwise(say="Hi"),
    )


def separate():
    return scenario(Separate)


def scripted():
    return scenario(Separate, scripted_turns=True)


def scenario(agent, **options):
    return Case(
        name="hello",
        agent=agent,
        **options,
        speeches=[UserSpeech(0.5, 1.5, "Hello")],
        policy=ScriptedModel().otherwise(say="Hi"),
    )
"""
    )
    return importlib.import_module("session_app")


def test_realtime_entrypoint_is_substituted_and_run_by_exact_runtime_class(application, capsys):
    res = run(application.realtime_case)
    substituted = res.events[0]["data"]["scenario"]["substituted"]
    assert "realtime_model" in substituted and "VoiceModel" in substituted["realtime_model"]
    assert res.report.outcome("L1") == "pass"
    assert main(["run", "session_app:realtime_case", "--json"]) == OK
    output = capsys.readouterr()
    assert json.loads(output.out)["valid"] is True


def test_existing_cases_and_init_disclose_scripted_turns(application, capsys):
    assert main(["init", "session_app:Separate"]) == OK
    capsys.readouterr()
    report = run(application.separate).report
    assert report.outcome("L1") == "pass"
    assert "silence-based turn detection" in report.session_scope
    assert report.session_scope in report.lines()
    assert main(["run", "session_app:scripted", "--json"]) == OK
    assert json.loads(capsys.readouterr().out)["session_scope"] == report.session_scope
    found = explore(application.scripted, workers=0, variables=(), faults=(), words=False)
    assert report.session_scope in found.describe()
    assert found.summary()["session_scope"] == report.session_scope


def test_a_case_that_declines_scripted_turns_is_refused(application):
    with pytest.raises(ValueError, match="silence-based turn detection"):
        run(application.scenario(application.Separate, scripted_turns=False))


def test_a_realtime_provider_on_the_agent_or_case_is_refused_by_name(application, capsys):
    with pytest.raises(ValueError, match="VoiceModel is a speech-to-speech model"):
        run(application.scenario(application.OwnModel, scripted_turns=True))
    case = application.scripted()
    case.session_kwargs["llm"] = application.VoiceModel()
    with pytest.raises(ValueError, match="VoiceModel is a speech-to-speech model"):
        run(case)
    assert main(["init", "--scripted-turns", "session_app:OwnModel"]) == OK
    generated = importlib.import_module("test_own_model")
    result = run(generated.own_model)
    assert "OwnModel.realtime_model" in result.events[0]["data"]["scenario"]["substituted"]
    result.assert_contracts(require=generated.REQUIRED)


def test_a_livekit_run_records_the_installed_untested_release(application, monkeypatch):
    import livekit.agents as lk

    monkeypatch.setattr(lk, "__version__", "1.8.999")
    result = run(application.scripted)
    assert result.events[0]["data"]["framework"]["support"] == "untested"
    assert "Untested framework release: livekit-agents 1.8.999" in result.report.session_scope
