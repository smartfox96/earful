"""``earful init`` for a Pipecat bot: a first test, written from the functions it registers."""

from __future__ import annotations

import importlib
import inspect
import re
from pathlib import Path
from typing import Any

import jsonschema
from pipecat.adapters.llm.schemas.direct_function import DirectFunctionWrapper
from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.services.llm_service import LLMService

from ..scripted.discovery import dry_boot
from ..scripted.env import VirtualEnv
from ..scripted.playbook import ScriptedModel
from ..scripted.scaffold import (
    Scaffold,
    effects_lines,
    literal,
    model_lines,
    placeholder,
    select_writes,
    tests_lines,
)
from ..scripted.scaffold_target import FileTarget, entrypoint_kind
from . import seams
from .case import Case, bot_context

_REFERENCE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


class _Reader(LLMService):
    """A model service that only collects what a bot registers on it."""

    def __init__(self) -> None:
        super().__init__()
        self.declared_names: dict[str, dict[str, Any] | None] = {}

    def register_function(self, function_name: str | None, handler: Any, **kwargs: Any) -> None:
        super().register_function(function_name, handler, **kwargs)
        if function_name is not None:
            self.declared_names.setdefault(function_name, None)

    def register_direct_function(self, handler: Any, **kwargs: Any) -> None:
        super().register_direct_function(handler, **kwargs)
        schema = DirectFunctionWrapper(handler).to_function_schema()
        self.declared_names[schema.name] = {
            "type": "object",
            "properties": schema.properties,
            "required": schema.required,
        }

    def unregister_function(self, function_name: str | None) -> None:
        super().unregister_function(function_name)
        if function_name is not None:
            self.declared_names.pop(function_name, None)

    def unregister_direct_function(self, handler: Any) -> None:
        super().unregister_direct_function(handler)
        self.declared_names.pop(DirectFunctionWrapper(handler).name, None)


def _resolve(reference: str) -> tuple[str, str, Any]:
    if not _REFERENCE.match(reference):
        raise ValueError(
            f"a bot is named as module:function, such as mybot.bot:booking_bot; got {reference!r}"
        )
    module, _, name = reference.partition(":")
    try:
        target = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as exc:
        raise ValueError(f"no bot {reference!r}: {exc}") from exc
    if inspect.isclass(target) or not callable(target):
        raise ValueError(
            f"{reference} is not a function. For Pipecat, `earful init` takes the function that "
            "registers the bot's functions on its model service and returns its LLMContext"
        )
    return module, name, target


def _needs(bot: Any) -> list[inspect.Parameter]:
    """What the bot cannot be called without, after the model service it is handed first."""
    parameters = list(inspect.signature(bot).parameters.values())
    if not parameters:
        raise ValueError(f"{bot.__name__} takes no model service: a bot is called as bot(llm)")
    return [
        p
        for p in parameters[1:]
        if p.default is inspect.Parameter.empty
        and p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]


def _given(needs: list[inspect.Parameter]) -> tuple[list[Any], dict[str, Any]]:
    positional = [None for p in needs if p.kind is inspect.Parameter.POSITIONAL_ONLY]
    named = {p.name: None for p in needs if p.kind is not inspect.Parameter.POSITIONAL_ONLY}
    return positional, named


def _functions(bot: Any, needs: list[inspect.Parameter]) -> dict[str, dict[str, Any] | None]:
    """Each function the bot registers or its context advertises, with its parameters where
    the context gives them."""
    reader = _Reader()
    positional, named = _given(needs)
    try:
        context = bot_context(bot, reader, *positional, **named)
    except Exception as exc:
        given = ", ".join(["llm", *("None" for _ in positional), *(f"{k}=None" for k in named)])
        raise ValueError(
            f"{bot.__name__}({given}) raised {type(exc).__name__}: {exc}. `earful init` calls "
            "the bot to read the functions it registers"
        ) from exc
    found: dict[str, dict[str, Any] | None] = {}
    tools = seams.advertised_tools(context)
    _schemas(found, tools)
    for name, params in reader.declared_names.items():
        if found.get(name) is None:
            found[name] = params
    return dict(sorted(found.items()))


def _schemas(found: dict[str, dict[str, Any] | None], tools: Any) -> None:
    if isinstance(tools, ToolsSchema):
        for schema in tools.standard_tools:
            if isinstance(schema, FunctionSchema):
                found[schema.name] = {
                    "type": "object",
                    "properties": schema.properties,
                    "required": schema.required,
                }
    elif isinstance(tools, list):
        for entry in tools:
            if isinstance(entry, FunctionSchema):
                found[entry.name] = {
                    "type": "object",
                    "properties": entry.properties,
                    "required": entry.required,
                }
            elif isinstance(entry, dict) and entry.get("type") == "function":
                fn = entry.get("function", entry)
                if isinstance(fn, dict) and isinstance(fn.get("name"), str):
                    params = fn.get("parameters")
                    found[fn["name"]] = (
                        {
                            "type": "object",
                            "properties": params.get("properties", {}),
                            "required": params.get("required", []),
                        }
                        if isinstance(params, dict)
                        else None
                    )


def _call(functions: dict[str, dict[str, Any] | None]) -> tuple[str, dict[str, Any]]:
    """The first function a call can be written for, and its arguments."""
    refused = []
    for name, parameters in functions.items():
        if parameters is None:
            return name, {}  # registered by name alone: it takes what the script gives
        arguments: dict[str, Any] = placeholder(parameters, parameters.get("$defs", {}))
        try:
            jsonschema.validate(arguments, parameters)
        except jsonschema.ValidationError as exc:
            refused.append(
                ValueError(
                    f"`earful init` cannot write a call of the function {name!r}: it has no "
                    f"value for the argument {'.'.join(map(str, exc.absolute_path))!r} that it "
                    f"accepts ({exc.message})"
                )
            )
            continue
        return name, arguments
    raise refused[0]


def scaffold(
    reference: str | FileTarget, *, writes: tuple[str, ...] = (), directory: Path = Path(".")
) -> Scaffold:
    """The first test of the bot ``reference`` names, as ``module:function``. Raises
    ``ValueError`` for a reference that does not name a bot function."""
    file = reference if isinstance(reference, FileTarget) else FileTarget.read(reference)
    if file is None:
        module, name, bot = _resolve(str(reference))
    else:
        module = None
        name, bot = file.name, file.target
        if inspect.isclass(bot) or not callable(bot):
            raise ValueError(f"{name} is not a function")
    entry = entrypoint_kind(bot) == "pipecat-ai"
    needs: list[inspect.Parameter] = []
    from .api import _quiet_framework

    with _quiet_framework():
        if entry:
            from .harness import run_case

            functions: dict[str, dict[str, Any] | None] = {}

            def collect(registered: set[str], advertised: Any) -> None:
                for n in registered - {"*"}:
                    functions.setdefault(n, None)
                _schemas(functions, advertised)

            dry_boot(
                Case(
                    name="init",
                    entrypoint=bot,
                    policy=ScriptedModel().otherwise(say="Ok."),
                    drain_delay=0.1,
                    drain_timeout=2.0,
                    allow_daemon_threads=True,
                ),
                run_case,
                collect,
                writes=bool(writes),
            )
        else:
            needs = _needs(bot)
            with VirtualEnv():
                functions = _functions(bot, needs)
    names = sorted(functions)
    selected = select_writes(writes, names)
    called, arguments = _call({n: functions[n] for n in selected}) if selected else ("", {})
    scenario = f"{name}_scenario"
    speech = "Turn" if entry else "UserSpeech"
    uses = ["Case", "Effect", "ScriptedModel", speech] if selected else None
    bound = set(uses or ["Case", "ScriptedModel", speech]) | {
        "model",
        scenario,
        "REQUIRED",
        "test_the_conversation_as_written",
        "test_every_timing_and_fault_near_it",
    }
    if selected:
        bound |= {"tool_failed", "tool_succeeded", "user_said", "CALL"}
    if needs:
        bound.add("bot")
    ref = "_target" if name in bound else name
    if file is None:
        imports = [
            f"from {module} import {name} as {ref}"
            if ref != name
            else f"from {module} import {name}"
        ]
    else:
        imports = file.imports(directory, alias=ref if ref != name else None)
    lines = [
        f'"""A first Earful test of {name}, written by `earful init`. Edit what is marked."""',
        "",
        f"from earful.pipecat import {', '.join(uses or ['Case', 'ScriptedModel', speech])}",
    ]
    if selected:
        lines += ["from earful.pipecat import tool_failed, tool_succeeded, user_said"]
    lines += ["", *imports, ""]
    if selected:
        block = model_lines(called, arguments, noun="function", owner="your bot")
        if functions[called] is None:
            at = next(n for n, line in enumerate(block) if line.startswith("CALL = "))
            block[at:at] = [
                f"# {called} is registered without a schema, so its arguments are not known:",
                "# give CALL the arguments it reads.",
            ]
        lines += block
    else:
        lines += [
            "# The scripted model. Add `.when(user_said(...), say=...)` rules before `otherwise`.",
            'model = ScriptedModel().otherwise(say="How can I help?")',
        ]
    lines += ["", ""]
    if needs:
        given = ", ".join(
            "None" if p.kind is inspect.Parameter.POSITIONAL_ONLY else f"{p.name}=None"
            for p in needs
        )
        lines += [
            "def bot(llm):",
            f"    # {name} is called with: {', '.join(p.name for p in needs)}.",
            "    # Supply a stand-in for dependencies your test exercises.",
            f"    return {ref}(llm, {given})",
            "",
            "",
        ]
    lines += [
        f"def {scenario}() -> Case:",
        "    return Case(",
        f"        name={literal(name)},",
        f"        entrypoint={ref}," if entry else f"        bot={'bot' if needs else ref},",
    ]
    if selected:
        lines += effects_lines(selected, noun="function", owner="the bot")
    lines += [
        "        speeches=[",
        '            Turn("Please help me with this."),'
        if speech == "Turn"
        else '            UserSpeech(start=0.5, end=2.5, transcript="Please help me with this."),',
        "        ],",
        "        policy=model,",
        "    )",
        "",
        "",
        *tests_lines(scenario, ["A2", "A3", "L1"] if selected else ["L1"]),
    ]
    source = "\n".join(lines) + "\n"
    return Scaffold(f"test_{name}.py", source, tuple(names), noun="functions")


__all__ = ["scaffold"]
