"""Integration tests for the Pipecat adapter, also run in a Pipecat-only environment."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")

from loguru import logger
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.frames.frames import (
    CancelFrame,
    EndWorkerFrame,
    FunctionCallResultProperties,
    LLMContextFrame,
    OutputAudioRawFrame,
    StartFrame,
    STTMuteFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from earful import pipecat as pc
from earful.cli import main
from earful.core import bundle, case, schema
from earful.core.ledger import Ledger
from earful.core.search import evaluate
from earful.pipecat import pipeline as pc_pipeline
from earful.pipecat import scenario
from earful.pipecat.cases import MENU
from earful.pipecat.sink import ClockedOutput
from earful.pipecat.tools import ToolWitness
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.voice import StampTable


def greeting():
    return pc.Case(
        "greeting",
        lambda llm: LLMContext(),
        [pc.UserSpeech(0.25, 0.75, "Hello")],
        pc.ScriptedModel().otherwise(say="Good morning. How are you?"),
        seconds_per_letter=0.04,
        tts_word_timestamps=True,
    )


def booking():
    def bot(llm):
        async def book(params):
            raise AssertionError("a declared effect replaces this service call")

        llm.register_function("book", book)
        return LLMContext()

    model = (
        pc.ScriptedModel()
        .when(pc.tool_succeeded(), say="Your table is booked.", claims=["table"])
        .when(pc.tool_failed(), call=("book", {"seats": 4}))
        .otherwise(call=("book", {"seats": 4}))
    )
    return pc.Case(
        "booking",
        bot,
        [pc.UserSpeech(0.25, 0.75, "A table for four.")],
        model,
        effects={"book": pc.Effect("table")},
        backend_mode="keyed",
    )


def events(result, kind):
    return [e["data"] for e in result.events if e["kind"] == kind]


def test_pipecat_fixture_builds_once_and_plays_a_whole_reply_as_one_utterance(earful):
    made = []

    def make():
        made.append(1)
        return greeting()

    result = earful.run(make, seed=14)
    assert made == [1]
    result.assert_contracts()
    assert schema.validate(result.events) == []
    assert result.hash == pc.run(greeting(), seed=14).hash
    assert result.events[0]["data"]["framework"]["name"] == "pipecat-ai"
    assert result.events[-1]["data"]["executor_calls"] == 0
    assert events(result, "user.transcript_final") == [{"speech": 0, "text": "Hello"}]
    (utterance,) = events(result, "tts.synthesized")
    assert utterance["call"] == 1 and utterance["part"] == 0
    assert utterance["text"] == "Good morning. How are you?"
    (played,) = events(result, "playout.finished")
    assert played["words_played"] == utterance["stamps"]
    assert played["text_played"] == utterance["text"]
    assert played["position_us"] == sum(utterance["word_samples"]) * 1_000_000 // 24000


def test_pipecat_booking_effect_is_linked_to_its_callback_and_keyed_retry():
    built = booking()
    result = pc.run(built)
    result.assert_contracts(require=["A2", "A3"])
    with pytest.raises(pc.ContractFailure, match=r"booking \(seed 0, pipecat-ai .*required A1\n"):
        result.assert_contracts(require=["A1"])
    with pytest.raises(ValueError, match="no contract rule 'A2'"):
        result.assert_contracts(allow=["A2"])
    header = result.events[0]["data"]["scenario"]
    assert header["effects"] == [{"tool": "book", "intent": "table"}]
    assert header["intents"] == [{"intent": "table", "tools": ["book"], "authorized": 1}]
    (called,) = events(result, "tool.called")
    (returned,) = events(result, "tool.returned")
    (requested,) = events(result, "effect.requested")
    assert called["arguments"] == requested["payload"] == {"seats": 4}
    assert requested["tool"] == called["tool"] == returned["tool"]
    assert returned["output"] == "R1" and returned["text"] == '"R1"'

    built.faults = [pc.Fault("backend.timeout", 1, 0.02)]
    with pytest.raises(pc.ContractFailure, match="A2/rule"):
        pc.run(built).assert_contracts()
    built.effects["book"] = pc.Effect("table", key=lambda args: f"table-for-{args['seats']}")
    fixed = pc.run(built)
    fixed.assert_contracts()
    assert len(events(fixed, "effect.deduplicated")) == 1


def test_pipecat_transcripts_arrive_at_their_own_deadlines():
    built = greeting()
    built.speeches = [
        pc.UserSpeech(0.1, 0.6, "First", stt_delay=2),
        pc.UserSpeech(0.8, 1.3, "Second", stt_delay=0.1),
    ]
    result = pc.run(built)
    origin = next(e["t_us"] for e in result.events if e["kind"] == "user.origin")
    assert [
        (e["data"]["speech"], e["t_us"] - origin)
        for e in result.events
        if e["kind"] == "user.transcript_final"
    ] == [(1, 1_400_000), (0, 2_600_000)]


def test_pipecat_fixture_accepts_a_prepared_scenario(earful):
    prepared = pc.Scenario.of(greeting)
    assert earful.run(prepared).hash == pc.run(greeting).hash


def test_pipecat_case_settings_and_delays_survive_serialization():
    built = replace(greeting(), tts_word_timestamps=None)
    built.delays = [pc.Delay("llm.ttft", 1, 0.7), pc.Delay("tts.ttfb", 1, 0.4)]
    data = scenario.describe(built, "test_pipecat:greeting", seed=21)
    assert case.validate(data) == []
    assert "tts_word_timestamps" not in data["settings"]
    assert scenario.build(data).tts_word_timestamps is None
    for explicit in (True, False):
        described = scenario.describe(
            replace(built, tts_word_timestamps=explicit), data["scenario"]
        )
        assert described["settings"]["tts_word_timestamps"] is explicit
        assert scenario.build(described).tts_word_timestamps is explicit
    assert data["settings"]["vad_start_us"] == 200_000
    assert scenario.describe(scenario.build(data), data["scenario"], 21) == data
    result = pc.run(greeting, data=data)
    assert result.hash == pc.run(built, seed=21).hash
    assert result.events[0]["data"]["scenario"]["providers"]["tts"]["word_timestamps"] is True
    assert events(result, "llm.response")[0]["ttft_us"] == 700_000
    assert events(result, "tts.synthesized")[0]["ttfb_us"] == 400_000
    data["settings"]["tts_word_timestamps"] = 1
    with pytest.raises(ValueError, match="takes a bool"):
        scenario.build(data)
    refused = evaluate(pc.Scenario.of(greeting).run, data)
    assert refused.why_not == "refused" and "takes a bool" in refused.refused


def test_pipecat_reports_unused_effects_and_rejects_unknown_retired_intents():
    built = booking()
    built.effects = {"book": pc.Effect("table"), "misspelled": pc.Effect("table")}
    result = pc.run(built)
    (line,) = result.report.unapplied
    assert "'misspelled' was declared and unused" in line
    built = greeting()
    built.speeches = [replace(built.speeches[0], retires=("unknown",))]
    with pytest.raises(ValueError, match="retires undeclared"):
        pc.run(built)


def test_pipecat_refuses_a_case_that_could_not_run_before_it_runs():
    built = replace(greeting(), bot=LLMContext())
    with pytest.raises(ValueError, match="bot is a function that is handed the model service"):
        pc.run(built)
    called = []
    built = replace(greeting(), bot=lambda llm: called.append(llm), backend_mode="idempotent")
    with pytest.raises(ValueError, match=r"choose from \['plain', 'keyed'\]"):
        pc.run(built)
    built = replace(built, backend_mode="plain", speeches=[pc.UserSpeech(0.75, 0.25, "Hello")])
    with pytest.raises(ValueError, match="the speech at 0.75 s ends at 0.25 s"):
        pc.run(built)
    assert not called


def test_pipecat_waits_for_the_final_turn_and_slow_tool():
    built = booking()
    built.drain_delay = 0
    built.user_speech_timeout = 2.2
    built.delays = [pc.Delay("backend.latency", 1, 3.0)]
    result = pc.run(built)
    assert len(events(result, "effect.committed")) == len(events(result, "tool.returned")) == 1
    result.assert_contracts()


def test_pipecat_waits_for_a_final_turn_the_pipeline_holds_open():
    built = booking()
    built.drain_delay = 0
    built.user_speech_timeout = 2.2  # the turn ends 2.2 s after the user stops
    built.speeches = [replace(s, expects_reply=False) for s in built.speeches]  # no L1 deadline
    result = pc.run(built)
    assert len(events(result, "effect.committed")) == 1


def test_pipecat_a_stalled_input_yields_invalid_evidence(monkeypatch):
    from earful.pipecat.providers import ScriptedSTT

    async def late(stt):
        await asyncio.sleep(100)
        stt.script.finish()

    monkeypatch.setattr(ScriptedSTT, "_script", late)
    built = greeting()
    built.drain_timeout = 2
    with pytest.raises(pc.InvalidRun, match="scripted input did not complete") as caught:
        pc.run(built)
    assert caught.value.result.events[-1]["t_us"] < 4_000_000
    assert not caught.value.result.report.valid


def test_pipecat_a_function_that_starts_a_thread_leaves_invalid_evidence():
    def bot(llm):
        async def look_up(params):
            worker = threading.Thread(target=lambda: None)
            worker.start()
            worker.join()
            await params.result_callback("found")

        llm.register_function("look_up", look_up)
        return LLMContext()

    built = replace(greeting(), bot=bot)
    built.policy = (
        pc.ScriptedModel().when(pc.tool_returned(), say="Found it.").otherwise(call=("look_up", {}))
    )
    with pytest.raises(pc.InvalidRun, match=r"work left the virtual clock \(threads started: 1\)"):
        pc.run(built)


@pytest.mark.parametrize("virtual", [True, False])
def test_pipecat_a_run_started_inside_a_running_loop_is_refused_in_one_line(virtual):
    async def inside():
        return pc.run_case(greeting(), virtual=virtual)

    with pytest.raises(RuntimeError, match="cannot be started from inside a running one"):
        asyncio.run(inside())


def test_pipecat_hangup_stops_the_user_and_settles_a_pending_write():
    built = booking()
    built.hangup = 3.0
    built.delays = [pc.Delay("backend.latency", 1, 10)]
    result = pc.run(built)
    kinds = [e["kind"] for e in result.events]
    assert (
        kinds.index("effect.requested")
        < kinds.index("user.hangup")
        < kinds.index("effect.committed")
    )
    assert events(result, "tool.cancelled")
    built = greeting()
    built.hangup = built.speeches[-1].end
    result = pc.run(built)
    assert events(result, "user.hangup") and not events(result, "user.transcript_final")


def test_pipecat_policy_errors_leave_invalid_evidence(earful):
    built = greeting()
    built.policy = pc.ScriptedModel()
    with pytest.raises(pc.InvalidRun, match="policy raised") as caught:
        earful.run(built)
    assert earful.runs == [caught.value.result]
    assert not caught.value.result.report.valid


def test_pipecat_cancellation_counts_only_the_samples_that_played():
    async def play():
        table = StampTable(sample_rate=24000)
        table.add(1, 0, "hi", 240)
        table.add(1, 1, "there", 240)
        ledger = Ledger(now_us, run="test")
        output = ClockedOutput(ledger, table)
        frame = OutputAudioRawFrame((table.audio(1) + table.audio(2)).tobytes(), 24000, 1)
        writing = asyncio.create_task(output.write_audio_frame(frame))
        await asyncio.sleep(0.015)
        writing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writing
        await output.cancel(CancelFrame())
        return ledger.events[-1]["data"]

    data = run_virtual(play)
    assert data["interrupted"] and data["position_us"] == 15_000 and data["pushed_us"] == 20_000
    assert data["words_played"] == [1] and data["words_completed_us"] == [10_000]
    assert data["word_cut"] == 2 and data["word_cut_samples"] == 120


@pytest.mark.parametrize("second, errors", [(240, 0), (239, 1)])
def test_pipecat_a_word_written_with_audio_missing_is_a_stamp_error(second, errors):
    """Three words of 10 ms. The one in the middle is written whole, or a sample short."""

    async def play():
        table = StampTable(sample_rate=24000)
        for index, word in enumerate(("hi", "there", "you")):
            table.add(1, index, word, 240)
        output = ClockedOutput(Ledger(now_us, run="test"), table)
        audio = table.audio(1) + table.audio(2)[:second] + table.audio(3)
        await output.write_audio_frame(OutputAudioRawFrame(audio.tobytes(), 24000, 1))
        await output.cancel(CancelFrame())
        return output.stamp_errors

    assert run_virtual(play) == errors


def test_pipecat_playout_preserves_gaps_between_chunks():
    async def play():
        table = StampTable(sample_rate=24000)
        ledger = Ledger(now_us, run="test")
        output = ClockedOutput(ledger, table)
        for index, word in enumerate(("hi", "there")):
            stamp = table.add(1, index, word, 240)
            if index:
                await asyncio.sleep(0.005)
            frame = OutputAudioRawFrame(table.audio(stamp).tobytes(), 24000, 1)
            await output.write_audio_frame(frame)
        await output.cancel(CancelFrame())
        return ledger.events[-1]["data"]

    data = run_virtual(play)
    assert data["words_completed_us"] == [10_000, 25_000]
    assert data["position_us"] == 20_000


@pytest.mark.parametrize("late_us, second_ends_us", [(5_000, 20_000), (20_001, 40_001)])
def test_pipecat_on_the_real_clock_a_chunk_that_comes_a_little_late_continues_the_audio(
    late_us, second_ends_us
):
    """The witness is told how late a write may be, as the harness tells it on the real clock."""

    async def play():
        table = StampTable(sample_rate=24000)
        ledger = Ledger(now_us, run="test")
        output = ClockedOutput(ledger, table, late_us=20_000)
        for index, word in enumerate(("hi", "there")):
            stamp = table.add(1, index, word, 240)
            if index:
                await asyncio.sleep(late_us / 1_000_000)
            frame = OutputAudioRawFrame(table.audio(stamp).tobytes(), 24000, 1)
            await output.write_audio_frame(frame)
        await output.cancel(CancelFrame())
        return ledger.events[-1]["data"], now_us()

    data, ended_us = run_virtual(play)
    assert data["words_completed_us"] == [10_000, second_ends_us]
    assert data["position_us"] == 20_000 and ended_us == second_ends_us


def test_pipecat_witness_forwards_intermediate_callbacks_and_records_only_the_final_result():
    from pipecat.services.llm_service import FunctionCallParams

    async def tool(params):
        await params.result_callback(
            "pending", properties=FunctionCallResultProperties(is_final=False)
        )
        await params.result_callback("café", properties=FunctionCallResultProperties(run_llm=False))

    async def invoke():
        ledger = Ledger(now_us, run="test")
        callback = AsyncMock()
        params = FunctionCallParams("work", "call1", {}, None, None, LLMContext(), callback)
        await ToolWitness(ledger, {}).wrap(tool)(params)
        assert [call.args[0] for call in callback.await_args_list] == ["pending", "café"]
        return [e["data"] for e in ledger.events if e["kind"] == "tool.returned"]

    (result,) = asyncio.run(invoke())
    assert result["text"] == '"café"'
    assert result["output"] == "café" and result["expects_reply"] is False


@pytest.mark.slow
def test_pipecat_search_keeps_and_replays_a_booking_bundle(earful, tmp_path, capsys, monkeypatch):
    found = earful.explore(
        booking, variables=(), faults=("backend.timeout",), words=False, workers=0
    )
    kept = earful.keep(found, "A2/rule", tmp_path / "kept")
    assert kept.manifest["framework"]["name"] == "pipecat-ai"
    loads = []
    load = bundle.load

    def recorded_load(path):
        loads.append(path)
        return load(path)

    monkeypatch.setattr(bundle, "load", recorded_load)
    replayed = earful.replay(tmp_path / "kept", repeats=2)
    assert replayed.reproduced and replayed.identical and replayed.repeatable
    assert main(["replay", str(tmp_path / "kept"), "--expect", "reproduced", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["identical_to_recorded"]
    assert loads == [kept.directory, kept.directory]


@pytest.mark.slow
def test_pipecat_search_from_the_command_line_names_the_kept_bundle_after_pipecat(tmp_path, capsys):
    narrow = ("--variables", "none", "--faults", "backend.timeout", "--no-words", "--workers", "0")
    kept = ("--keep", "A2/rule", "--out", str(tmp_path), "--json")
    assert main(["search", "test_pipecat:booking", *narrow, *kept]) == 1
    (directory,) = tmp_path.iterdir()
    assert directory.name == f"pc-{scenario.environment()['pipecat-ai']}.booking.A2-rule"
    assert json.loads(capsys.readouterr().out)["bundles"]["A2/rule"]["directory"] == str(directory)
    assert bundle.load(directory).manifest["framework"]["name"] == "pipecat-ai"


RAN_IN = "EARFUL_TEST_RAN_IN"  # a file that takes the id of each process a run was made in


def _noting_its_process(llm):
    with open(os.environ[RAN_IN], "a") as noted:
        noted.write(f"{os.getpid()}\n")
    return LLMContext()


def greeting_that_notes_its_process():
    return replace(greeting(), bot=_noting_its_process)


def test_pipecat_workers_run_an_importable_scenario_in_a_fresh_interpreter(monkeypatch, tmp_path):
    noted = tmp_path / "processes"
    monkeypatch.setenv(RAN_IN, str(noted))
    options = {"variables": ("llm.ttft",), "faults": (), "words": False}
    found = pc.explore("test_pipecat:greeting_that_notes_its_process", workers=1, **options)
    ran_in = [int(line) for line in noted.read_text().split()]
    (worker,) = set(ran_in) - {os.getpid()}
    here = pc.explore(greeting, workers=0, **options)
    assert ran_in.count(worker) >= len(found.tried) == len(here.tried) > 0
    assert [t.outcome.hash for t in found.tried] == [t.outcome.hash for t in here.tried]
    assert found.original.hash == pc.run(greeting).hash
    with pytest.raises(ValueError, match="has to be importable"):
        pc.explore(greeting(), workers=1, **options)


@pytest.mark.slow
def test_pipecat_runs_a_scenario_on_both_clocks_and_the_real_run_is_never_evidence():
    """Agreement depends on the machine, so only what holds on any machine is asserted."""
    built = greeting()
    built.drain_delay = 0
    monotonic = time.monotonic
    checked = pc.cross_check(built, runs=1)
    assert time.monotonic is monotonic
    (real,), (comparison,) = checked.real, checked.comparisons
    assert checked.virtual[0]["data"]["clock"] == "virtual" and real[0]["data"]["clock"] == "real"
    assert schema.validity(checked.virtual) == []
    reasons = schema.validity(real)
    assert reasons[0] == "the run was on the real clock"
    # A busy machine delays the loop, and a run it spoiled is one the comparison cannot use.
    assert comparison.unusable == tuple(reasons[1:])
    assert comparison.unusable or comparison.drift_us > 0
    assert checked.lines()[0].startswith("greeting on pipecat-ai ")
    with pytest.raises(ValueError, match="at least one real-clock run"):
        pc.cross_check(built, runs=0)


PAGE = Path(__file__).resolve().parents[1] / "docs/pipecat.md"


@pytest.mark.slow
def test_pipecat_documented_example_runs_from_pytest_and_the_installed_cli(tmp_path):
    page = PAGE.read_text()
    code, *_others = re.findall(r"```python\n(.*?)```", page, flags=re.DOTALL)
    (tmp_path / "test_greeting.py").write_text(code)

    def command(*args):
        return subprocess.run(
            [sys.executable, "-m", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout

    from doc_examples import commands

    package = tmp_path / "mybot"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "bot.py").write_text(
        (PAGE.parents[1] / "examples/pipecat_booking/bot.py").read_text()
    )
    for program, *args in commands(str(PAGE)):
        if program == "earful":
            output = command(program, *args)
            if args[0] == "report":
                assert "pipecat-ai" in output
            elif args[0] == "init":
                assert (tmp_path / "test_booking_bot.py").is_file()
        elif program == "pytest" and "test_greeting.py" in args:
            assert "1 passed" in command(program, *args)
    searched = subprocess.run(
        [
            sys.executable,
            "-m",
            "earful",
            "search",
            "test_greeting:greeting",
            "--workers",
            "0",
            "--variables",
            "user.hangup",
            "--faults",
            "none",
            "--no-words",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert searched.returncode == 1, searched.stdout + searched.stderr
    assert " judged, 1 contract rule(s) broken" in searched.stdout
    assert "M1/rule 5  in " in searched.stdout  # a hangup during the last word


def test_pipecat_the_skill_for_coding_agents_uses_only_what_the_pipecat_adapter_has():
    """Its section for Pipecat is parsed: imports, keyword arguments and names in code type."""
    import ast
    import importlib

    import earful

    skill = (Path(__file__).resolve().parents[1] / "skills" / "earful" / "SKILL.md").read_text()
    section = skill.partition("\n## A Pipecat bot\n")[2].partition("\n## ")[0]
    assert section, "the skill has a section for Pipecat"
    (block,) = re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", section, flags=re.DOTALL))
    trees = [ast.parse(block)]
    for span in spans:
        try:
            trees.append(ast.parse(span))
        except SyntaxError:
            continue  # prose in code type: a command, a rule's name, a fragment
    known = {}
    for node in ast.walk(trees[0]):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("earful"):
            module = importlib.import_module(node.module)
            for alias in node.names:
                assert hasattr(module, alias.name), f"{node.module} has no {alias.name}"
                known[alias.name] = getattr(module, alias.name)
    known.setdefault("Effect", pc.Effect)
    methods = {"when": pc.ScriptedModel.when, "otherwise": pc.ScriptedModel.otherwise}
    checked = 0
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id in known:
                target = known[node.func.id]
            elif isinstance(node.func, ast.Attribute) and node.func.attr in methods:
                target = methods[node.func.attr]
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "assert_contracts":
                target = pc.RunResult.assert_contracts
            else:
                continue
            takes = inspect.signature(target).parameters
            for keyword in node.keywords:
                assert keyword.arg in takes, f"{ast.unparse(node.func)} takes no {keyword.arg}"
                checked += 1
    assert checked >= 8
    fields = set(inspect.signature(pc.Case).parameters)
    ends = {f"ends.{name}" for name in inspect.signature(pc.Ends).parameters}
    for span in spans:
        name = span.rstrip("=")
        if re.fullmatch(r"[A-Za-z_]+", name):
            assert name in fields or hasattr(pc, name) or hasattr(earful, name), name
        elif span.startswith("ends."):
            assert span in ends, span


MYBOT = """
from pipecat.services.llm_service import FunctionCallParams


def register_functions(llm, reservations):
    async def create_reservation(params: FunctionCallParams) -> None:
        receipt = await reservations.create(params.arguments["party_size"])
        await params.result_callback(f"Booked: {receipt}.")

    llm.register_function("create_reservation", create_reservation)
"""


def test_pipecat_the_test_the_skill_shows_a_coding_assistant_runs_as_written(pytester):
    skill = (Path(__file__).resolve().parents[1] / "skills" / "earful" / "SKILL.md").read_text()
    section = skill.partition("\n## A Pipecat bot\n")[2].partition("\n## ")[0]
    (shown,) = re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)
    (pytester.path / "mybot").mkdir()
    (pytester.path / "mybot" / "__init__.py").write_text("")
    (pytester.path / "mybot" / "bot.py").write_text(MYBOT)
    pytester.makepyfile(test_booking=shown)
    result = pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-p", "no:asyncio", "-k", "as_written"
    )
    result.assert_outcomes(passed=1, deselected=1)


def test_pipecat_documented_pipeline_runs_as_written(pytester):
    page = PAGE.read_text()
    _first, shown, *_others = re.findall(r"```python\n(.*?)```", page, flags=re.DOTALL)
    assert "pipeline=pipeline" in shown
    pytester.makepyfile(test_greeting=shown)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:asyncio")
    result.assert_outcomes(passed=1)
    for refused in ("VADProcessor", "TurnAnalyzerUserTurnStopStrategy", "vad_analyzer"):
        assert f"`{refused}`" in page  # the limits name what the tests above refuse


def test_pipecat_a_bot_that_speaks_first_greets_before_the_user_says_anything(tmp_path):
    """The page's recipe, run as it is shown."""
    page = (Path(__file__).resolve().parents[1] / "docs" / "pipecat.md").read_text()
    (shown,) = [
        b for b in re.findall(r"```python\n(.*?)```", page, flags=re.DOTALL) if "SpeaksFirst" in b
    ]
    path = tmp_path / "speaks_first.py"
    path.write_text(shown)
    spec = importlib.util.spec_from_file_location("speaks_first", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = pc.run(module.greets)
    result.assert_contracts()
    kinds = [e["kind"] for e in result.events]
    first = events(result, "llm.response")[0]
    assert first["text"] == "Welcome to the restaurant. How can I help?"
    assert kinds.index("llm.response") < kinds.index("user.vad_start")
    assert kinds.index("playout.started") < kinds.index("user.vad_start")

    case = module.greets()
    case.speeches = [pc.Turn("Wait.", barge_in=0.3, duration=1.0)]
    interrupted = pc.run_case(case)
    start = next(e["t_us"] for e in interrupted.events if e["kind"] == "playout.started")
    origin = next(e["t_us"] for e in interrupted.events if e["kind"] == "user.origin")
    assert (
        interrupted.events[0]["data"]["scenario"]["speeches"][0]["start_us"]
        == start - origin + 300000
    )


class _Chimes(FrameProcessor):
    """Plays a chime of its own as the pipeline starts, as hold music would."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame):
            chime = bytes([0x10, 0x27]) * 2400  # 0.1 s of a loud constant sample, at 24 kHz
            await self.push_frame(OutputAudioRawFrame(chime, 24_000, 1))


def test_pipecat_a_processor_that_plays_its_own_audio_makes_the_run_invalid():
    case = greeting()

    def pipeline(ends):
        built = pc_pipeline.standard(case.user_speech_timeout, case.user_turn_stop_timeout)(ends)
        at = built.index(ends.output)
        return [*built[:at], _Chimes(), *built[at:]]

    case = replace(case, pipeline=pipeline)
    with pytest.raises(pc.InvalidRun, match="audio samples reached the sink altered"):
        pc.run(case)


def _around(case, processor, before):
    """``case`` with ``processor`` in Earful's pipeline, just before the one named ``before``."""

    def pipeline(ends):
        built = pc_pipeline.standard(case.user_speech_timeout, case.user_turn_stop_timeout)(ends)
        at = built.index(getattr(ends, before))
        return [*built[:at], processor(), *built[at:]]

    return replace(case, pipeline=pipeline)


class _MutesAtFirst(FrameProcessor):
    """Mutes the recognizer as the pipeline starts and unmutes it 3 s later."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_frame(STTMuteFrame(mute=True))
            self.create_task(self._unmute(), "unmute")

    async def _unmute(self):
        await asyncio.sleep(3.0)
        await self.push_frame(STTMuteFrame(mute=False))


def test_pipecat_speech_that_ends_while_the_recognizer_is_muted_has_no_transcript():
    case = replace(
        greeting(),
        speeches=[pc.UserSpeech(1.0, 2.0, "Hello there."), pc.UserSpeech(4.0, 5.0, "Hello again.")],
    )
    events = pc.run(_around(case, _MutesAtFirst, "stt")).events
    finals = [e["data"]["text"] for e in events if e["kind"] == "user.transcript_final"]
    assert finals == ["Hello again."]


class _Welcomes(FrameProcessor):
    """Speaks a welcome of the application's own as the pipeline starts."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_frame(TTSSpeakFrame("Welcome to the restaurant."))


def test_pipecat_text_a_processor_speaks_is_judged_as_text_the_application_spoke():
    result = pc.run(_around(greeting(), _Welcomes, "tts"))
    result.assert_contracts()
    welcome = events(result, "tts.synthesized")[0]
    assert (welcome["call"], welcome["part"], welcome["text"]) == (
        None,
        0,
        "Welcome to the restaurant.",
    )
    judged = [v for v in result.report.results["M1"].verdicts if v.instance == {"utterance": 1}]
    assert [v.outcome for v in judged] == ["pass"]  # played, and remembered


class _Breaks(FrameProcessor):
    """Raises on the context it should hand the model."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            raise RuntimeError("the processor broke")  # noqa: TRY004 - a fault, not a type
        await self.push_frame(frame, direction)


def test_pipecat_a_processor_that_raises_makes_the_run_invalid_with_its_error():
    with pytest.raises(pc.InvalidRun, match="Error processing frame: the processor broke"):
        pc.run(_around(greeting(), _Breaks, "llm"))


def _ends_the_call(llm):
    async def end_call(params):
        await params.result_callback("Goodbye.")
        await params.llm.push_frame(EndWorkerFrame(), FrameDirection.UPSTREAM)

    llm.register_function("end_call", end_call)
    return LLMContext()


def test_pipecat_a_bot_that_ends_the_call_is_judged_on_what_happened_before():
    case = pc.Case(
        "ends",
        _ends_the_call,
        [pc.UserSpeech(0.5, 1.5, "That is all, goodbye.")],
        pc.ScriptedModel()
        .when(pc.tool_returned("end_call"), say="Bye.")
        .otherwise(call=("end_call", {})),
    )
    result = pc.run(case)
    result.assert_contracts()
    assert [e["name"] for e in events(result, "tool.called")] == ["end_call"]
    assert [s["text"] for s in events(result, "tts.synthesized")] == ["Bye."]
    assert result.events[-1]["kind"] == "run.end"


def test_pipecat_reads_async_tool_results_from_the_context():
    from pipecat.processors.aggregators import async_tool_messages

    from earful.pipecat.providers import summarize

    messages = [
        {
            "role": "assistant",
            "tool_calls": [{"id": "one", "function": {"name": "book", "arguments": "{}"}}],
        },
        async_tool_messages.build_started_message("one"),
        async_tool_messages.build_intermediate_result_message("one", '"working"'),
        async_tool_messages.build_final_result_message("one", '"café"'),
    ]
    outputs = [i for i in summarize(messages, {}, None) if i["type"] == "function_call_output"]
    assert len(outputs) == 1
    assert (outputs[0]["name"], outputs[0]["call_id"], outputs[0]["output"]) == (
        "book",
        "one",
        '"café"',
    )


def test_tool_result_is_an_error_when_it_matches_the_recorded_refusal():
    from earful.pipecat.memory import summarize

    messages = [
        {"role": "tool", "tool_call_id": "one", "content": "refused"},
        {"role": "tool", "tool_call_id": "two", "content": "ok"},
        {"role": "tool", "tool_call_id": "three", "content": "refused"},
    ]
    items = summarize(messages, {"one": "refused", "two": "refused"}, None)
    assert [item["is_error"] for item in items] == [True, False, False]


def test_pipecat_recognizes_a_framework_refusal_without_an_application_tool():
    built = greeting()
    built.policy = (
        pc.ScriptedModel()
        .when(pc.tool_failed(), say="I could not do that.")
        .when(pc.tool_returned(), say="That worked.")
        .otherwise(call=("missing", {}))
    )
    result = pc.run_case(built, require_valid=False)  # a call the script got wrong
    assert not events(result, "tool.called")
    assert events(result, "llm.response")[-1]["text"] == "I could not do that."


async def _book(params):
    await params.result_callback(await pc.effect("table", dict(params.arguments)))


async def book(params, seats: int):
    """Book a table.

    Args:
        seats: How many people.
    """
    await params.result_callback(await pc.effect("table", {"seats": seats}))


def _registered(llm):
    llm.register_function("book", _book)
    return LLMContext()


def _direct(llm):
    return LLMContext(tools=ToolsSchema(standard_tools=[book]))


def _advertised(llm):
    schema = FunctionSchema(
        name="book",
        description="Book a table.",
        properties={"seats": {"type": "integer"}},
        required=["seats"],
        handler=_book,
    )
    return LLMContext(tools=ToolsSchema(standard_tools=[schema]))


@pytest.mark.parametrize("bot", [_registered, _direct, _advertised])
@pytest.mark.parametrize("declared", [False, True])
def test_pipecat_witnesses_a_tool_however_it_is_registered(bot, declared):
    built = replace(booking(), bot=bot, backend_mode="plain")
    if not declared:
        built.effects, built.intents = {}, [pc.Intent("table")]
    result = pc.run(built)
    result.assert_contracts()
    assert result.events[0]["data"]["scenario"]["witnessed_tools"] == ["book"]
    (called,) = events(result, "tool.called")
    (returned,) = events(result, "tool.returned")
    (requested,) = events(result, "effect.requested")
    assert called["name"] == "book" and called["arguments"] == {"seats": 4}
    assert requested["tool"] == called["tool"] == returned["tool"] and returned["output"] == "R1"
    outcomes = result.report.outcomes()
    assert outcomes["A2"] == outcomes["M2"] == outcomes["L1"] == "pass"


_SEATS = "the tool takes ['seats'] and needs ['seats']"


@pytest.mark.parametrize(
    ("bot", "call", "why"),
    [
        (
            _registered,
            ("boook", {"seats": 4}),
            "'boook', which the bot has not registered; it has ['book']",
        ),
        (_direct, ("book", {"seat": 4}), f"'book' with the arguments ['seat']; {_SEATS}"),
        (_advertised, ("book", {}), f"'book' with the arguments []; {_SEATS}"),
        (
            _advertised,
            ("book", {"seats": 4, "day": "Friday"}),
            f"'book' with the arguments ['day', 'seats']; {_SEATS}",
        ),
    ],
)
def test_pipecat_a_scripted_call_no_registered_function_can_take_makes_the_run_invalid(
    bot, call, why
):
    model = pc.ScriptedModel().when(pc.tool_returned(), say="Done.").otherwise(call=call)
    built = replace(booking(), bot=bot, policy=model, effects={}, intents=[pc.Intent("table")])
    with pytest.raises(pc.InvalidRun) as refused:
        pc.run(built)
    assert refused.value.reasons == [f"harness error: call 1: the scripted model called {why}"]


def test_pipecat_scripted_model_forwards_non_context_frames(monkeypatch):
    from pipecat.services.llm_service import LLMService

    from earful.pipecat.providers import ScriptedLLM

    ledger = Ledger(lambda: 0)
    model = ScriptedLLM(
        ledger, pc.ScriptedModel(), [], ToolWitness(ledger, {}), ttft_us={}, duration_us={}
    )
    frame, direction = StartFrame(), FrameDirection.DOWNSTREAM
    processed, forwarded = AsyncMock(), AsyncMock()
    monkeypatch.setattr(LLMService, "process_frame", processed)
    monkeypatch.setattr(model, "push_frame", forwarded)
    asyncio.run(model.process_frame(frame, direction))
    processed.assert_awaited_once_with(frame, direction)
    forwarded.assert_awaited_once_with(frame, direction)


def test_pipecat_scripted_model_records_the_request_before_the_reply(monkeypatch):
    from earful.pipecat.providers import ScriptedLLM

    async def generate():
        ledger = Ledger(now_us)
        ledger.append("harness", "run.start")
        witness = ToolWitness(ledger, {})
        model = ScriptedLLM(
            ledger,
            pc.ScriptedModel().otherwise(say="Hello."),
            [],
            witness,
            ttft_us={},
            duration_us={},
        )
        monkeypatch.setattr(model, "push_frame", AsyncMock())
        context = LLMContext([{"role": "user", "content": "Good morning."}])
        await model._generate(context, 1)
        return ledger.events

    recorded = run_virtual(generate)
    request, response = [
        event for event in recorded if event["kind"] in {"llm.request", "llm.response"}
    ]
    assert (request["kind"], response["kind"]) == ("llm.request", "llm.response")
    assert request["data"]["call"] == response["data"]["call"] == 1
    assert request["data"]["items"][0]["text"] == "Good morning."


def test_pipecat_scripted_user_forwards_pipeline_frames(monkeypatch):
    from earful.pipecat.user import ScriptedUser
    from earful.scripted.world import WorldOrigin

    async def forward():
        ledger = Ledger(now_us)
        user = ScriptedUser(
            ledger, [], WorldOrigin(ledger), asyncio.Event(), start_secs=0.2, stop_secs=0.3
        )
        frame = EndWorkerFrame()
        direction = FrameDirection.DOWNSTREAM
        processed, forwarded = AsyncMock(), AsyncMock()
        monkeypatch.setattr(FrameProcessor, "process_frame", processed)
        monkeypatch.setattr(user, "push_frame", forwarded)
        await user.process_frame(frame, direction)
        processed.assert_awaited_once_with(frame, direction)
        forwarded.assert_awaited_once_with(frame, direction)

    asyncio.run(forward())


def test_pipecat_scripted_user_pushes_vad_start_and_stop_frames(monkeypatch):
    from pipecat.frames.frames import VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame

    from earful.pipecat.user import ScriptedUser
    from earful.scripted.world import WorldOrigin

    async def speak():
        ledger = Ledger(now_us)
        ledger.append("harness", "run.start")
        user = ScriptedUser(
            ledger,
            [pc.UserSpeech(0.25, 0.75, "Hello")],
            WorldOrigin(ledger),
            asyncio.Event(),
            start_secs=0.2,
            stop_secs=0.3,
        )
        pushed = AsyncMock()
        monkeypatch.setattr(user, "push_frame", pushed)
        await user._script()
        return [call.args[0] for call in pushed.await_args_list]

    started, stopped = run_virtual(speak)
    assert isinstance(started, VADUserStartedSpeakingFrame) and started.start_secs == 0.2
    assert isinstance(stopped, VADUserStoppedSpeakingFrame) and stopped.stop_secs == 0.3


def test_pipecat_a_function_registered_after_bot_returns_is_refused():
    """The header is written before the run, so it could not name the function."""

    def bot(llm):
        async def confirm(params):
            await params.result_callback("confirmed")

        async def look_up(params):
            llm.register_function("confirm", confirm)
            await params.result_callback("found")

        llm.register_function("look_up", look_up)
        return LLMContext()

    model = (
        pc.ScriptedModel()
        .when(pc.tool_returned("confirm"), say="Confirmed.")
        .when(pc.tool_returned("look_up"), call=("confirm", {}))
        .otherwise(call=("look_up", {}))
    )
    case = pc.Case("late", bot, [pc.UserSpeech(0.5, 1.5, "Look it up.")], model)
    late = r"the bot registered 'confirm' after bot\(\) returned, so the run's header does not list"
    with pytest.raises(ValueError, match=late):
        pc.run(case)


def test_pipecat_witnesses_registered_tools_through_a_public_service_view():
    from types import SimpleNamespace

    from pipecat.services.llm_service import LLMService

    from earful.pipecat import seams
    from earful.scripted import patches

    class PublicService:
        def get_llm_adapter(self):
            return SimpleNamespace(builtin_tools={"managed": object()})

        def register_function(self, name, handler, **kwargs):
            handlers[name] = handler

    handlers = {}
    service = PublicService()
    with patches.scope(), seams.tap_llm_registrations() as tap:
        src = LLMService()
        src.register_function("book", _book)
        src.register_function("managed", _book)
        assert seams.builtin_tool_names(service) == {"managed"}
        tap.records[service] = tap.records[src]
        target = PublicService()
        tap.copy(service, target)
        assert handlers == {"book": _book}


def test_pipecat_a_function_registered_by_name_alone_takes_whatever_arguments_the_script_gives():
    model = (
        pc.ScriptedModel()
        .when(pc.tool_returned(), say="Done.")
        .otherwise(call=("book", {"seat": 4}))
    )
    result = pc.run(replace(booking(), bot=_registered, policy=model))
    assert events(result, "tool.called")[0]["arguments"] == {"seat": 4}


def interruption():
    return pc.Case(
        "interruption",
        lambda llm: LLMContext(),
        [pc.UserSpeech(0.25, 0.75, "What is on the menu?"), pc.UserSpeech(3.0, 4.0, "Stop.")],
        pc.ScriptedModel()
        .when(pc.user_said("Stop"), say="Okay.")
        .otherwise(say="Tonight we have a roasted squash soup to start. Then a grilled sea bass."),
        tts_word_timestamps=True,
    )


def test_pipecat_a_user_who_speaks_over_a_reply_cuts_it_and_the_bot_remembers_what_played():
    result = pc.run(interruption)
    result.assert_contracts()
    assert result.hash == pc.run(interruption).hash
    origin = next(e["t_us"] for e in result.events if e["kind"] == "user.origin")
    cut, after = events(result, "playout.finished")
    assert cut["interrupted"] and cut["text_played"] == "Tonight we have a"
    assert (cut["word_cut"], cut["word_cut_samples"]) == (5, 9120) and not after["interrupted"]
    clears = [e["t_us"] - origin for e in result.events if e["kind"] == "sink.clear"]
    assert clears[-1] == 3_200_000  # the VAD reports the second speech 0.2 s after it starts
    history = events(result, "history.final")[0]["items"]
    replies = [(i["text"], i["interrupted"]) for i in history if i.get("role") == "assistant"]
    assert replies == [("Tonight we have a roasted", True), ("Okay.", False)]
    outcomes = result.report.outcomes()
    assert outcomes["M1"] == outcomes["M2"] == outcomes["L1"] == outcomes["L2"] == "pass"


@pytest.mark.parametrize(("stop_at", "cut"), [(4.2, "roaste"), (6.8, "sl")])
def test_pipecat_a_reply_cut_inside_a_word_while_it_is_generated_keeps_its_attribution(
    stop_at, cut
):
    """On the interruption Pipecat gives the voice the sentence written so far."""
    case = pc.Case(
        "cut_while_generating",
        lambda llm: LLMContext(),
        [
            pc.UserSpeech(0.5, 2.5, "Tell me about the menu."),
            pc.UserSpeech(stop_at, stop_at + 1.0, "Stop."),
        ],
        pc.ScriptedModel()
        .when(pc.user_said("Stop"), say="Okay, stopping.")
        .otherwise(say=MENU, ttft=0.3, duration=6.0),
        tts_word_timestamps=True,
    )
    result = pc.run(case)
    cut_short = events(result, "tts.synthesized")[0]
    assert (cut_short["call"], cut_short["part"]) == (1, 0)
    assert cut_short["text"].split()[-1] == cut and MENU.startswith(cut_short["text"])
    outcomes = result.report.outcomes()
    assert outcomes["M1"] == outcomes["L1"] == "pass"
    result.assert_contracts()


def test_pipecat_a_user_who_speaks_before_the_first_token_cancels_the_reply_unheard():
    case = pc.Case(
        "barge_in_generating",
        lambda llm: LLMContext(),
        [
            pc.UserSpeech(0.5, 2.5, "Tell me about the menu."),
            pc.UserSpeech(4.0, 5.0, "Actually, just the specials."),
        ],
        pc.ScriptedModel()
        .when(pc.user_said("specials"), say="The special is sea bass.")
        .otherwise(say="Tonight we have soup and fish.", ttft=2.0, duration=3.0),
    )
    result = pc.run(case)
    result.assert_contracts()
    spoken = [(s["call"], s["text"]) for s in events(result, "tts.synthesized")]
    assert spoken == [(2, "The special is sea bass.")]  # nothing of the first reply
    (over,) = [v for v in result.report.results["L2"].verdicts if v.instance == {"speech": 1}]
    assert (over.outcome, over.findings[0].code) == ("not_exercised", "no-reply-under-way")


def test_pipecat_a_bot_that_starts_with_history_records_it_and_is_judged_without_it():
    earlier = [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi, I called earlier."},
        {"role": "assistant", "content": "Welcome back."},
    ]
    case = pc.Case(
        "seeded",
        lambda llm: LLMContext(messages=[dict(m) for m in earlier]),
        [pc.UserSpeech(0.5, 1.5, "A table for two, please.")],
        pc.ScriptedModel().otherwise(say="Of course."),
    )
    result = pc.run(case)
    history = result.events[0]["data"]["scenario"]["history"]
    assert [(i["role"], i["text"]) for i in history] == [(m["role"], m["content"]) for m in earlier]
    outcomes = result.report.outcomes()
    assert outcomes["M2"] == outcomes["L1"] == "pass"
    assert "history" not in pc.run(greeting()).events[0]["data"]["scenario"]


def test_pipecat_a_reply_spoken_across_two_audio_contexts_is_one_utterance():
    """Pipecat ends an audio context that waits 3 s for its next sentence."""
    built = greeting()
    built.policy = pc.ScriptedModel().otherwise(say="Good morning to you. How are you today?")
    built.delays = [pc.Delay("llm.duration", 1, 9.0)]
    result = pc.run(built)
    result.assert_contracts()
    (utterance,) = events(result, "tts.synthesized")
    assert utterance["text"] == "Good morning to you. How are you today?"
    assert utterance["call"] == 1 and utterance["part"] == 0
    first, second = events(result, "playout.finished")
    assert first["utterances"] == second["utterances"] == [utterance["utterance"]]
    assert first["words_played"] + second["words_played"] == utterance["stamps"]


def test_pipecat_a_reply_waits_for_its_first_audio_once_whatever_audio_contexts_it_takes():
    """The second sentence is synthesized as the model finishes, in a new audio context."""
    built = greeting()
    built.policy = pc.ScriptedModel().otherwise(say="Good morning to you. How are you today?")
    built.delays = [pc.Delay("llm.duration", 1, 9.0)]
    result = pc.run(built)
    (utterance,) = events(result, "tts.synthesized")
    (answered,) = [e["t_us"] for e in result.events if e["kind"] == "llm.response"]
    first, second = [e["t_us"] for e in result.events if e["kind"] == "playout.started"]
    assert first == utterance["started_us"] + utterance["ttfb_us"]
    assert second == answered + 9_000_000


def test_pipecat_a_voice_slower_than_pipecat_waits_is_judged():
    """Before 1.18, Pipecat reports an audio context that got no audio within 3 s. The run
    is still evidence: what Pipecat said of itself is an event, without the context's
    random id. From 1.18 it waits while the request is running, and reports nothing."""
    import pipecat

    built = replace(greeting(), tts_word_timestamps=None)
    built.delays = [pc.Delay("tts.ttfb", 1, 3.3)]
    result = pc.run(built)
    assert result.report.valid and result.hash == pc.run(built).hash
    (utterance,) = events(result, "tts.synthesized")
    (played,) = [e["t_us"] for e in result.events if e["kind"] == "playout.started"]
    assert played == utterance["started_us"] + utterance["ttfb_us"] == 5_050_000
    if tuple(int(part) for part in pipecat.__version__.split(".")[:2]) >= (1, 18):
        assert not events(result, "fw.error")
        assert result.events[-1]["data"]["framework_warnings"] == 0
        return
    (reported,) = events(result, "fw.error")
    assert reported["error"] == "TTS context # completed with no audio"
    assert result.events[-1]["data"]["framework_warnings"] == 1


class _Complains(FrameProcessor):
    """Reports an error of its own, naming a random id, as the pipeline starts."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_error("context 123e4567-e89b-12d3-a456-426614174000 went quiet")


def test_pipecat_an_error_a_processor_reports_without_an_exception_is_an_event_of_the_run():
    """The run stays valid, and the event carries the error with its random id taken out."""
    built = _around(greeting(), _Complains, "llm")
    result = pc.run(built)
    assert result.report.valid and result.hash == pc.run(built).hash
    (reported,) = events(result, "fw.error")
    assert reported["error"] == "context # went quiet"
    assert result.events[-1]["data"]["framework_warnings"] == 1


def test_pipecat_search_is_quiet(tmp_path, capsys):
    from earful.pipecat.cases import cough_during_tool_call
    from earful.pipecat.harness import run_case

    source = "earful.pipecat.cases:cough_during_tool_call"
    sink = logger.add(sys.stderr, level="DEBUG")
    try:
        pc.run(source)
        assert "DEBUG" not in capsys.readouterr().err
        found = pc.explore(source, variables=(), faults=(), words=False, workers=0)
        assert "DEBUG" not in capsys.readouterr().err
        kept = pc.keep(found, "L1/milestone 3", tmp_path / "kept")
        assert "DEBUG" not in capsys.readouterr().err
        assert pc.replay(kept, repeats=1).reproduced
        assert "DEBUG" not in capsys.readouterr().err

        run_case(cough_during_tool_call())
        assert "DEBUG" in capsys.readouterr().err
    finally:
        logger.remove(sink)


def test_pipecat_adapter_warns_once_when_it_is_imported_on_an_untested_release(imported_on):
    imported_on("pipecat-ai", "1.16.999").warns_once()


def test_pipecat_outside_the_range_is_refused_by_the_command_before_the_adapter_loads(imported_on):
    imported_on("pipecat-ai", "1.19.0").is_refused()


def test_pipecat_a_name_an_untested_release_lacks_is_reported_with_the_tested_release(imported_on):
    said = imported_on("pipecat-ai", "1.16.999").lacks("pipecat.clocks.base_clock")
    assert said.startswith(
        "ImportError: earful.pipecat cannot be imported on pipecat-ai 1.16.999, which is not a "
        "tested release (import of pipecat.clocks.base_clock halted"
    )
    assert said.endswith("The tested releases are: 1.16.0, 1.17.0, 1.18.0")


def test_pipecat_help_shows_each_public_function_as_a_function_of_the_adapter():
    for name in ("run", "explore", "cross_check", "keep", "replay"):
        function = getattr(pc, name)
        assert inspect.isfunction(function) and function.__doc__
        assert (function.__module__, function.__qualname__) == ("earful.pipecat.api", name)
    assert "source: 'str | Case | Callable[[], Case] | ScenarioBase[Any]'" in str(
        inspect.signature(pc.run)
    )


def test_the_command_writes_none_of_pipecats_debug_log(tmp_path, monkeypatch):
    monkeypatch.delenv("LOGURU_LEVEL", raising=False)
    (tmp_path / "logged_case.py").write_text(
        "from loguru import logger\n"
        "from earful.pipecat.cases import greeting\n"
        'logger.debug("loading the scenario")\n'
    )
    done = subprocess.run(
        [sys.executable, "-m", "earful", "run", "logged_case:greeting"],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert done.returncode == 0, done.stderr
    debug = [line for line in done.stderr.splitlines() if "DEBUG" in line]
    assert not debug, debug


def exits_in_a_function():
    def bot(llm):
        async def stop(params):
            sys.exit(0)

        llm.register_function("stop", stop)
        return LLMContext()

    return replace(greeting(), bot=bot, policy=pc.ScriptedModel().otherwise(call="stop"))


@pytest.mark.slow
def test_a_pipecat_function_that_exits_is_refused_in_one_line():
    done = subprocess.run(
        [sys.executable, "-m", "earful", "run", "test_pipecat:exits_in_a_function"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert done.returncode == 2 and not done.stdout
    assert done.stderr.splitlines() == ["earful: tool 'stop' called sys.exit(0)"]


def test_a_pipecat_run_records_the_installed_untested_release(monkeypatch):
    import pipecat

    from earful.pipecat.cases import greeting

    monkeypatch.setattr(pipecat, "__version__", "1.17.999")
    result = pc.run(greeting)
    assert result.events[0]["data"]["framework"]["support"] == "untested"
    assert "Untested framework release: pipecat-ai 1.17.999" in result.report.session_scope


def test_pipecat_silent_tool_result_callback_none_passes_l1():
    def bot(llm):
        async def record_note(params):
            await params.result_callback(None)

        llm.register_function("record_note", record_note)
        return LLMContext()

    model = (
        pc.ScriptedModel()
        .when(pc.tool_returned(), say="Should not be called.")
        .otherwise(say="Noted.", call=("record_note", {}))
    )
    result = pc.run(
        pc.Case(
            "silent_tool_none",
            bot,
            [pc.UserSpeech(0.25, 0.75, "Take a note.")],
            model,
        )
    )
    result.assert_contracts(require=["L1"])
    (returned,) = events(result, "tool.returned")
    assert returned["expects_reply"] is False
    assert len(events(result, "llm.request")) == 1


@pytest.mark.parametrize("cancel_on_interruption", [True, False])
def test_pipecat_cancelled_tool_timeout_is_marked_is_error(cancel_on_interruption):
    def bot(llm):
        async def create_reservation(params):
            await asyncio.sleep(20)
            await params.result_callback({"ok": await pc.effect("book-table", {})})

        llm.register_function(
            "create_reservation",
            create_reservation,
            timeout_secs=5,
            cancel_on_interruption=cancel_on_interruption,
        )
        return LLMContext()

    model = (
        pc.ScriptedModel()
        .when(pc.tool_succeeded(), say="Your table is booked.", claims=["book-table"])
        .when(
            pc.tool_failed() & (lambda ctx: len(ctx.tool_results) >= 2),
            say="Sorry, I could not book that.",
        )
        .when(pc.tool_failed(), say="Let me try once more.", call=("create_reservation", {}))
        .otherwise(say="Booking now.", call=("create_reservation", {}))
    )
    result = pc.run(
        pc.Case(
            f"timeout_cancel_{cancel_on_interruption}",
            bot,
            [pc.UserSpeech(0.5, 2.5, "Book a table.")],
            model,
            intents=[pc.Intent("book-table")],
        )
    )
    result.assert_contracts()
    reqs = events(result, "llm.request")
    outputs = [
        item for req in reqs for item in req["items"] if item["type"] == "function_call_output"
    ]
    assert outputs and all(item["is_error"] is True for item in outputs)


def test_pipecat_summarize_marks_cancelled_async_payload_as_error():
    from pipecat.processors.aggregators import async_tool_messages

    from earful.pipecat.memory import summarize

    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "book", "arguments": "{}"}}
            ],
        },
        async_tool_messages.build_cancelled_message("c1"),
    ]
    items = summarize(messages, {}, None)
    (out,) = [item for item in items if item["type"] == "function_call_output"]
    assert out["call_id"] == "c1" and out["is_error"] is True


def test_pipecat_llm_faults_and_token_usage():
    # llm.tool_only strips text and executes the tool
    built = booking()
    built.policy = (
        pc.ScriptedModel()
        .when(pc.tool_succeeded(), say="Done.", claims=["table"])
        .otherwise(say="One moment.", call=("book", {"seats": 4}))
    )
    built.faults = [pc.Fault("llm.tool_only", 1)]
    res = pc.run(built)
    res.assert_contracts()
    resps = events(res, "llm.response")
    assert resps[0]["text"] == "" and len(resps[0]["tool_calls"]) == 1
    assert resps[0]["usage"]["input_tokens"] > 0 and resps[0]["usage"]["output_tokens"] > 0
    inj = events(res, "provider.fault_injected")
    assert {"of": "llm.tool_only", "nth": 1, "us": None} in inj

    # llm.cancelled_stream drops tool calls and truncates text
    cancelled = replace(built, faults=[pc.Fault("llm.cancelled_stream", 1)])
    res_c = pc.run(cancelled)
    resp_c = events(res_c, "llm.response")[0]
    assert resp_c["text"] == "One" and resp_c["tool_calls"] == []
    assert events(res_c, "tool.called") == []

    # llm.stall records provider.fault_injected and preserves scripted duration_us
    stalled = replace(greeting(), faults=[pc.Fault("llm.stall", 1, 0.4)])
    res_s = pc.run(stalled)
    assert {"of": "llm.stall", "nth": 1, "us": 400_000} in events(res_s, "provider.fault_injected")
    assert events(res_s, "llm.response")[0]["duration_us"] == 300_000


def test_pipecat_tts_pacing_rate_burst_and_stall():
    base = greeting()
    base.policy = pc.ScriptedModel().otherwise(say=MENU)
    res_default = pc.run(base)
    assert "chunk_interval_us" not in res_default.events[0]["data"]["scenario"]["providers"]["tts"]
    synth_default = next(e for e in res_default.events if e["kind"] == "tts.synthesized")
    play_default = next(e for e in res_default.events if e["kind"] == "playout.started")

    slow = replace(base, tts_synthesis_rate=1.0)
    res_slow = pc.run(slow)
    assert res_slow.events[0]["data"]["scenario"]["providers"]["tts"]["chunk_interval_us"] == 20_000
    synth_slow = next(e for e in res_slow.events if e["kind"] == "tts.synthesized")
    play_slow = next(e for e in res_slow.events if e["kind"] == "playout.started")
    assert play_slow["t_us"] == play_default["t_us"]
    assert synth_slow["t_us"] > synth_default["t_us"]

    burst = replace(base, faults=[pc.Fault("tts.burst", 1)])
    res_burst = pc.run(burst)
    synth_burst = next(e for e in res_burst.events if e["kind"] == "tts.synthesized")
    assert synth_burst["t_us"] < synth_default["t_us"]
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["source"] == "world"
        and e["data"] == {"of": "tts.burst", "nth": 1, "us": None}
        for e in res_burst.events
    )

    stalled = replace(base, faults=[pc.Fault("tts.stall", 1, 0.4)])
    res_stall = pc.run(stalled)
    synth_stall = next(e for e in res_stall.events if e["kind"] == "tts.synthesized")
    assert synth_stall["t_us"] >= synth_default["t_us"] + 350_000
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["source"] == "world"
        and e["data"] == {"of": "tts.stall", "nth": 1, "us": 400_000}
        for e in res_stall.events
    )


def test_pipecat_sink_post_chunk_clear_and_stopped_respect_completed_utterance(monkeypatch):
    from pipecat.frames.frames import (
        BotStoppedSpeakingFrame,
        InterruptionFrame,
        OutputAudioRawFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection
    from pipecat.transports.base_output import BaseOutputTransport

    from earful.core.ledger import Ledger
    from earful.pipecat.sink import SAMPLE_RATE, ClockedOutput
    from earful.scripted.clock import now_us, run_virtual
    from earful.scripted.voice import StampTable

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(BaseOutputTransport, "process_frame", _noop)
    monkeypatch.setattr(BaseOutputTransport, "push_frame", _noop)

    async def _run(trigger: str):
        ledger = Ledger(now_us, run="sink-post-chunk")
        table = StampTable(sample_rate=SAMPLE_RATE)
        stamp = table.add(1, 0, "done", 2400)
        pcm = table.audio(stamp).tobytes()
        sink = ClockedOutput(ledger, table, is_utterance_open=lambda _u: False)
        frame = OutputAudioRawFrame(pcm, SAMPLE_RATE, 1)
        await sink.write_audio_frame(frame)
        if trigger == "interruption":
            await sink.process_frame(InterruptionFrame(), FrameDirection.DOWNSTREAM)
        else:
            assert sink._segment is not None
            sink._segment.cleared = True
            await sink.push_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        return ledger.events

    for trigger in ("interruption", "stopped"):
        evs = run_virtual(lambda t=trigger: _run(t))
        (finished,) = [e["data"] for e in evs if e["kind"] == "playout.finished"]
        assert finished["interrupted"] is False, trigger
        assert finished["text_played"] == "done"


def test_pipecat_self_unregistering_function_does_not_mark_normal_result_as_error():
    """PC3: a one-shot tool that unregisters itself before invoking result_callback is recorded
    as a normal tool return rather than an unknown-function error."""

    def bot(llm):
        async def verify_otp(params):
            params.llm.unregister_function("verify_otp")
            await params.result_callback({"verified": True})

        llm.register_function("verify_otp", verify_otp)
        return LLMContext()

    model = (
        pc.ScriptedModel()
        .when(pc.tool_succeeded("verify_otp"), say="Verified.")
        .otherwise(call=("verify_otp", {}))
    )
    result = pc.run(
        pc.Case(
            "self_unregister",
            bot,
            [pc.UserSpeech(0.5, 1.5, "My code is 1234.")],
            model,
        )
    )
    result.assert_contracts(require=["M2"])
    reqs = events(result, "llm.request")
    outputs = [
        item for req in reqs for item in req["items"] if item["type"] == "function_call_output"
    ]
    assert len(outputs) == 1 and outputs[0]["is_error"] is False
