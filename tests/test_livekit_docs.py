"""The pages agree with the LiveKit adapter: its settings, its names and the searches they quote."""

import ast
import inspect
import pickle
import pydoc
import re
import subprocess
import sys

import pytest

pytest.importorskip("livekit.agents")

from test_docs import (
    QUICKSTART,
    README,
    REPORT_DOC,
    ROOT,
    SEARCH_MENTIONED,
    TESTING_DOC,
    _commands,
    _stubs,
)

from earful.scripted.releases import SUPPORT


def test_every_setting_the_livekit_adapter_has_is_documented():
    from earful.livekit.scenario import SETTINGS

    assert set(SETTINGS) <= SEARCH_MENTIONED, sorted(set(SETTINGS) - SEARCH_MENTIONED)


def test_every_name_the_testing_page_imports_from_earful_exists():
    import ast
    import importlib

    blocks = re.findall(r"```python\n(.*?)```", TESTING_DOC + REPORT_DOC, flags=re.DOTALL)
    assert blocks
    imported = []
    for block in blocks:
        for node in ast.walk(ast.parse(block)):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("earful"):
                module = importlib.import_module(node.module)
                for alias in node.names:
                    assert hasattr(module, alias.name), f"{node.module} has no {alias.name}"
                    imported.append(alias.name)
    assert {"run", "explore", "keep", "replay", "ScriptedModel", "Effect", "effect"} <= set(
        imported
    )
    assert {"render", "render_bundle"} <= set(imported)


def test_help_shows_each_public_function_as_a_function_of_the_adapter():
    import earful.livekit as adapter

    for name in ("run", "explore", "cross_check", "keep", "replay"):
        function = getattr(adapter, name)
        shown = pydoc.render_doc(function, renderer=pydoc.plaintext)
        said = f"Python Library Documentation: function {name} in module earful.livekit.api\n"
        assert inspect.isfunction(function) and shown.startswith(said) and function.__doc__
        assert pickle.loads(pickle.dumps(function)) is function
    assert str(inspect.signature(adapter.run)) == (
        "(source: 'str | Case | Callable[[], Case] | ScenarioBase[Any]', *, "
        "data: 'dict[str, Any] | None' = None, seed: 'int | None' = None) -> 'RunResult'"
    )


def test_the_quickstart_and_the_search_page_quote_the_cases_the_example_search_plans():
    import livekit.agents as lk

    release = SUPPORT["livekit-agents"].tested[-1]
    done = subprocess.run(
        [sys.executable, "-m", "earful", "search", "test_booking:booking"]
        + ["--max-runs", "1", "--workers", "0"],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT / "examples" / "booking",
    )
    (planned,) = re.findall(r"^(earful: (\d+) cases .*)$", done.stderr, re.MULTILINE)
    line, cases = planned
    line = re.sub(r"\. The budget of 1 runs covers 0 of them", "", line)
    if lk.__version__ == release:
        assert f"```\n{line}\n```" in (ROOT / "docs" / "search.md").read_text()
        assert (
            f"booking on livekit-agents {release}: {cases} cases tried, {cases} judged"
            in QUICKSTART
        )
        assert f"Earful ran the conversation {cases} times" in QUICKSTART
    else:
        assert int(cases) > 0
        assert f"booking on livekit-agents {release}:" in QUICKSTART


def test_the_testing_page_quotes_the_cases_its_search_plans():
    import livekit.agents as lk
    from test_inline import CONFIRMS_ANYTHING, booking

    from earful.livekit import explore

    release = SUPPORT["livekit-agents"].tested[-1]
    plans = []
    explore(booking(CONFIRMS_ANYTHING), planned=plans.append, max_runs=1)
    page, cases = (ROOT / "docs" / "testing.md").read_text(), plans[0].cases
    if lk.__version__ == release:
        assert (
            f"inline_booking on livekit-agents {release}: {cases} cases tried, {cases} judged"
            in page
        )
        assert f"The default search above is {cases} cases." in page
        assert f"the {cases} cases of section 5 across workers" in " ".join(page.split())
    else:
        assert cases > 0
        assert f"inline_booking on livekit-agents {release}:" in page


SKILL = (ROOT / "skills" / "earful" / "SKILL.md").read_text()


def test_the_skill_for_coding_agents_uses_only_what_exists():
    """The skill's code is parsed: its imports, keyword arguments and names in code type."""
    import ast
    import importlib

    import earful
    import earful.livekit as adapter

    front, _, body = SKILL.removeprefix("---\n").partition("\n---\n")
    assert SKILL.startswith("---\nname: earful\n") and "\ndescription: " in "\n" + front
    # The section for Pipecat is held to the Pipecat adapter by tests/test_pipecat.py.
    before, _, rest = body.partition("\n## A Pipecat bot\n")
    body = before + "\n## " + rest.partition("\n## ")[2]

    blocks = re.findall(r"```python\n(.*?)```", body, flags=re.DOTALL)
    spans = re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", body, flags=re.DOTALL))
    trees = [ast.parse(block) for block in blocks]
    for span in spans:
        try:
            trees.append(ast.parse(span))
        except SyntaxError:
            continue  # prose in code type: a command, a rule's name, a fragment

    known = {}
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("earful"):
                module = importlib.import_module(node.module)
                for alias in node.names:
                    assert hasattr(module, alias.name), f"{node.module} has no {alias.name}"
                    known[alias.name] = getattr(module, alias.name)
    assert {"Case", "Effect", "ScriptedModel", "UserSpeech", "effect", "run", "explore"} <= set(
        known
    )

    methods = {"when": adapter.ScriptedModel.when, "otherwise": adapter.ScriptedModel.otherwise}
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
                target = adapter.RunResult.assert_contracts
            else:
                continue
            takes = inspect.signature(target).parameters
            for keyword in node.keywords:
                assert keyword.arg in takes, f"{ast.unparse(node.func)} takes no {keyword.arg}"
                checked += 1
    assert checked >= 10

    elsewhere = {"pytest", "earful", "AgentSession"}
    for span in spans:
        if re.fullmatch(r"[A-Za-z_]+", span) and span not in elsewhere:
            assert hasattr(adapter, span) or hasattr(earful, span), f"the package has no {span}"

    commands = _commands()
    named = set(re.findall(r"`earful ([a-z]+) ", body))
    assert named and named <= set(commands), named - set(commands)
    assert "skills/earful/SKILL.md" in README


def test_the_signatures_on_the_api_page_are_those_of_the_code():
    import earful
    import earful.livekit as adapter
    from earful.pytest_plugin import Earful

    kinds = inspect.Parameter
    checked = set()
    for holder, stub in _stubs():
        if holder is None:
            target = getattr(adapter, stub.name, None) or getattr(earful, stub.name)
        else:
            target = getattr(Earful if holder == "Earful" else getattr(adapter, holder), stub.name)
        named = [*stub.args.posonlyargs, *stub.args.args]
        defaults = [None] * (len(named) - len(stub.args.defaults)) + stub.args.defaults
        said = [(a.arg, kinds.POSITIONAL_OR_KEYWORD, d) for a, d in zip(named, defaults)]
        if stub.args.vararg:
            said.append((stub.args.vararg.arg, kinds.VAR_POSITIONAL, None))
        said += [
            (a.arg, kinds.KEYWORD_ONLY, d)
            for a, d in zip(stub.args.kwonlyargs, stub.args.kw_defaults)
        ]
        if stub.args.kwarg:
            said.append((stub.args.kwarg.arg, kinds.VAR_KEYWORD, None))
        real = list(inspect.signature(target).parameters.values())
        where = f"{holder + '.' if holder else ''}{stub.name}"
        assert [(name, kind) for name, kind, _ in said] == [(p.name, p.kind) for p in real], where
        for (name, _, default), parameter in zip(said, real):
            if default is None:
                assert parameter.default is kinds.empty, f"{where}: {name} has a default"
            else:
                assert ast.literal_eval(default) == parameter.default, f"{where}: {name}"
        checked.add(where)
    functions = {"run", "run_case", "explore", "cross_check", "keep", "replay", "reply", "effect"}
    assert functions | {"check", "ScriptedModel.when", "RunResult.assert_contracts"} <= checked
    assert {
        f"Earful.{name}"
        for name in (
            "run",
            "explore",
            "keep",
            "replay",
            "record",
            "metamorphic",
            "diff",
            "cross_check",
        )
    } <= checked


def _documented():
    text = (ROOT / "docs" / "compatibility.md").read_text()
    text = text.split("## The options Earful models on LiveKit")[1].split("\n## ")[0]
    session, agent = text.split("`Agent` options.")

    def rows(table):
        return {
            line.split(" | ")[0]: line.split(" | ")[1]
            for line in table.splitlines()
            if line.startswith(("| `", "| Any"))
        }

    return rows(session), rows(agent)


def _names(cells):
    return {name for cell in cells for name in re.findall(r"`([a-z_]+)`", cell)}


def test_the_compatibility_page_lists_the_options_the_code_does():
    from earful.livekit import options

    session, agent = _documented()
    modelled = options.PASSED.keys() | options.FROM_CASE.keys() | options.REFUSED.keys()
    assert _names(session) == modelled
    passed = [cell for cell, does in session.items() if does == "Passed as they are"]
    assert _names(passed) == options.PASSED.keys()
    refused = [cell for cell, does in session.items() if does.startswith("Refused")]
    assert _names(refused) <= options.REFUSED.keys()
    named = options.AGENT_RUN | options.AGENT_TURNS | options.AGENT_REFUSED.keys()
    keys_of_turn_handling = {"enabled", "min_duration", "false_interruption_timeout"}
    assert named <= _names(agent) <= named | keys_of_turn_handling


def test_the_page_on_scripting_the_model_runs_as_written():
    """Each block builds its model, and each model answers the conversation it is shown for."""
    from earful.livekit import ScriptedModel

    page = (ROOT / "docs" / "scripting.md").read_text()
    blocks = re.findall(r"```python\n(.*?)```", page, flags=re.DOTALL)
    assert len(blocks) == 3
    built = []
    for block in blocks:
        names: dict = {}
        exec(compile(block, "scripting.md", "exec"), names)  # noqa: S102
        assert isinstance(names["model"], ScriptedModel)
        built.append(names)

    def said(model, *items):
        return model(list(items))

    user = {"type": "message", "role": "user", "text": "A table for four tonight, please."}
    failed = {"type": "function_call_output", "call_id": "c1", "name": "create_reservation"}
    first, retries, cancels = (names["model"] for names in built)
    assert said(first, user).tool_calls[0].name == "create_reservation"
    error = {**failed, "output": "timed out", "is_error": True}
    assert said(retries, user, error).tool_calls  # it tries once more
    again = {**error, "call_id": "c2"}
    assert not said(retries, user, error, again).tool_calls  # and then gives up
    cancel = {"type": "message", "role": "user", "text": "Actually, cancel that."}
    assert (
        said(cancels, user, cancel).text == "Understood."
        and not said(cancels, user, cancel).tool_calls
    )
    assert built[2]["speeches"][1].retires == ("book-table",)


@pytest.mark.slow
@pytest.mark.walkthrough
def test_the_testing_page_runs_its_examples_in_a_booking_application(tmp_path, monkeypatch):
    import shutil

    import livekit.agents as lk
    from doc_examples import blocks, execute

    from earful.livekit import run
    from earful.pytest_plugin import Earful

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EARFUL_WORKERS", "0")
    package = tmp_path / "myapp"
    package.mkdir()
    (package / "__init__.py").touch()
    application = (ROOT / "examples/booking/agent.py").read_text()
    (package / "agent.py").write_text(
        application.replace(
            "reservations: Reservations)", "reservations: Reservations | None = None)"
        )
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    for module in ("myapp", "myapp.agent", "myapp.scenarios"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    page = "docs/testing.md"
    names = {}
    for block in blocks(page, "python"):
        if "failures/double-booking" in block:
            if "def test_" in block:
                shutil.copytree(
                    ROOT / "tests/bundles/lk-1.5.6.book_then_interrupt.A2-rule",
                    "failures/double-booking",
                    dirs_exist_ok=True,
                )
            else:
                continue  # the capture: test_both_pages_capture_the_double_booking_from_one_search
        if "cross_check(" in block and lk.__version__ != "1.5.6":
            continue  # the page quotes the historical real-clock control
        execute(page, block, names)
        if "case = Case(" in block:
            run(names["case"]).assert_contracts()
        if (
            "def test_a_booking_is_made_once_and_confirmed_truthfully" in block
            and lk.__version__ == SUPPORT["livekit-agents"].tested[-1]
        ):
            test = names["test_a_booking_is_made_once_and_confirmed_truthfully"]
            if "earful" in inspect.signature(test).parameters:
                test(Earful(tmp_path / "evidence", workers=0))
            else:
                test()
        elif "cross_check(" in block:
            assert len(names["checked"].comparisons) == 3
        elif "def policy(" in block:
            assert names["policy"]([]).tool_calls
        elif (
            "def test_the_double_booking_stays_fixed" in block
            and lk.__version__ == SUPPORT["livekit-agents"].tested[-1]
        ):
            names["test_the_double_booking_stays_fixed"]()


@pytest.mark.slow
@pytest.mark.walkthrough
def test_the_search_page_runs_as_printed(tmp_path, monkeypatch):
    """Its commands. test_both_pages_capture_the_double_booking_from_one_search runs its Python."""
    from doc_examples import commands

    from earful.cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EARFUL_WORKERS", "0")
    (tmp_path / "tests").symlink_to(ROOT / "tests", target_is_directory=True)
    for program, *args in commands("docs/search.md"):
        assert program == "earful" and main(args) == 0


@pytest.mark.slow
@pytest.mark.walkthrough
def test_both_pages_capture_the_double_booking_from_one_search(tmp_path, monkeypatch):
    """The search page and the testing page print the same search on livekit-agents 1.5.6. Each
    page's code runs as printed; the second search of the scenario is the first one's result."""
    import livekit.agents as lk
    from doc_examples import blocks, execute

    import earful.livekit
    from earful.livekit.scenario import Scenario

    if lk.__version__ != "1.5.6":
        pytest.skip("the pages capture the double booking on livekit-agents 1.5.6")
    monkeypatch.setenv("EARFUL_WORKERS", "0")
    explore, searched = earful.livekit.explore, {}

    def explore_once(source, **options):
        scenario = Scenario.of(source)
        assert scenario.reference, "only a named scenario is searched once for both pages"
        key = (scenario.reference, scenario.make, repr(sorted(options.items())))
        if key not in searched:
            searched[key] = explore(source, **options)
        return searched[key]

    monkeypatch.setattr(earful.livekit, "explore", explore_once)
    captures = [("docs/search.md", block) for block in blocks("docs/search.md", "python")]
    captures += [
        ("docs/testing.md", block)
        for block in blocks("docs/testing.md", "python")
        if "failures/double-booking" in block and "def test_" not in block
    ]
    assert len(captures) == 2
    for place, (page, block) in enumerate(captures):
        directory = tmp_path / str(place)
        directory.mkdir()
        monkeypatch.chdir(directory)
        names = {}
        execute(page, block, names)  # the testing page's block also replays what it kept
        assert names["kept"].directory.is_dir()
    assert len(searched) == 1


@pytest.mark.slow
@pytest.mark.walkthrough
def test_the_testing_pages_command_sequence_builds_a_replayable_bundle(tmp_path, monkeypatch):
    import livekit.agents as lk
    from doc_examples import commands

    from earful.cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("EARFUL_WORKERS", "0")
    package = tmp_path / "myapp"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "agent.py").write_text((ROOT / "examples/booking/agent.py").read_text())
    (package / "scenarios.py").write_text(
        "from breaks import as_written_confirms_a_failed_booking as booking\n"
    )
    for module in ("myapp", "myapp.agent", "myapp.scenarios"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    for program, command, *arguments in commands("docs/testing.md"):
        assert program == "earful"
        bundle_label = f"lk-{SUPPORT['livekit-agents'].tested[-1]}."
        args = [arg.replace(bundle_label, f"lk-{lk.__version__}.") for arg in arguments]
        assert main([command, *args]) == (1 if command == "search" else 0)
    assert (tmp_path / "report.html").read_text().startswith("<!DOCTYPE html>")


@pytest.mark.slow
@pytest.mark.walkthrough
def test_each_saved_case_page_runs_its_commands_on_the_named_release(monkeypatch, capsys):
    import livekit.agents as lk
    from doc_examples import commands

    from earful.cli import BROKEN, NO_VERDICT, OK, main

    monkeypatch.chdir(ROOT)
    for page in (ROOT / "docs/cases").glob("*.md"):
        for program, *arguments in commands(str(page)):
            if program != f".venvs/lk-{lk.__version__}/bin/earful":
                continue
            status = main(arguments)
            output = capsys.readouterr().out
            if arguments[0] == "crosscheck":
                assert "of 3 real-clock runs agree" in output, (page, arguments, output)
                # A busy machine can leave a real-clock run with audio played ahead of time.
                unusable = re.findall(
                    r"^run \d: cannot be compared\n((?:    .*\n?)+)", output, re.MULTILINE
                )
                reasons = [line.strip() for lines in unusable for line in lines.splitlines()]
                expected = (NO_VERDICT,) if unusable else (OK, BROKEN)
                assert status in expected, (page, arguments, output)
                assert all(r.startswith("playout ran ahead of its audio") for r in reasons), output
            else:
                assert status == (BROKEN if arguments[0] == "check" else OK), (page, arguments)


def test_the_quickstart_quotes_what_earful_init_says_of_the_worker(tmp_path, monkeypatch, capsys):
    import shutil

    from doc_examples import blocks

    from earful.cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.delitem(sys.modules, "worker", raising=False)
    shutil.copy(ROOT / "examples/worker/worker.py", tmp_path)
    assert main(["init", "worker:DriveThruAgent"]) == 2
    assert "DriveThruAgent(userdata=None) raised" in capsys.readouterr().err
    assert main(["init", "worker.py:entrypoint", "-o", "test_first.py"]) == 0
    (warning,) = (line for line in capsys.readouterr().err.splitlines() if "warning" in line)
    assert warning in [block.strip() for block in blocks("docs/quickstart.md", "text")]
    monkeypatch.delitem(sys.modules, "worker", raising=False)
