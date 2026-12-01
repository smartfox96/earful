"""``earful init``: a first test for an agent, written from the agent's own function tools."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import re
from typing import Any

import jsonschema
import livekit.agents as lk
import pydantic
from livekit.agents import llm as lk_llm

from ..core.search import CaseRefused
from ..scripted.playbook import ScriptedModel
from ..scripted.scaffold import (
    Scaffold,
    effects_lines,
    literal,
    model_lines,
    placeholder,
    select_writes,
    snake,
    tests_lines,
)
from .case import Case
from .config import _session_kwargs
from .options import agent_refusal

_REFERENCE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
_TOOLS = (lk_llm.FunctionTool, lk_llm.RawFunctionTool)


def _resolve(reference: str) -> tuple[str, str, Any]:
    if not _REFERENCE.match(reference):
        raise ValueError(
            f"an agent is named as module:Class, such as myapp.agent:SupportAgent; "
            f"got {reference!r}"
        )
    module, _, name = reference.partition(":")
    try:
        target = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as exc:
        raise ValueError(f"no agent {reference!r}: {exc}") from exc
    if not (inspect.isclass(target) and issubclass(target, lk.Agent)):
        raise ValueError(
            f"{reference} is not a class of agent (a subclass of livekit.agents.Agent). "
            "`earful init` writes a test for a livekit-agents agent class or a Pipecat bot function"
        )
    return module, name, target


def _needs(agent: type[lk.Agent]) -> list[inspect.Parameter]:
    # The arguments the agent cannot be constructed without.
    wanted = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    parameters = list(inspect.signature(agent.__init__).parameters.values())[1:]  # not self
    return [
        p
        for p in parameters
        if p.default is inspect.Parameter.empty
        and p.kind in (*wanted, inspect.Parameter.KEYWORD_ONLY)
    ]


def _given(needs: list[inspect.Parameter]) -> tuple[list[Any], dict[str, Any]]:
    positional = [None for p in needs if p.kind is inspect.Parameter.POSITIONAL_ONLY]
    named = {p.name: None for p in needs if p.kind is not inspect.Parameter.POSITIONAL_ONLY}
    return positional, named


def _tools(agent: type[lk.Agent], needs: list[inspect.Parameter]) -> list[Any]:
    """The agent's tools, read from one built as the test will build it, and why if it cannot be."""
    build: Any = agent
    positional, named = _given(needs)
    try:
        instance = build(*positional, **named)
        found = instance.tools
    except Exception as exc:
        given = ", ".join([*("None" for _ in positional), *(f"{k}=None" for k in named)])
        raise ValueError(
            f"{agent.__name__}({given}) raised {type(exc).__name__}: {exc}. "
            "`earful init` builds the agent to read its tools"
        ) from exc
    case = Case(name="init", agent=agent, speeches=[], policy=ScriptedModel(), scripted_turns=True)
    loop = asyncio.new_event_loop()
    try:
        session = lk.AgentSession(loop=loop, **_session_kwargs(case))
        if reason := agent_refusal(instance, session):
            raise ValueError(reason)
    finally:
        loop.close()
    tools = sorted((t for t in found if isinstance(t, _TOOLS)), key=lambda t: t.info.name)
    return tools


def _arguments(tool: Any) -> dict[str, Any]:
    """A value for each argument ``tool`` requires, or ``ValueError`` if the tool refuses them."""
    name = tool.info.name
    try:
        if isinstance(tool, lk_llm.RawFunctionTool):
            parameters = tool.info.raw_schema.get("parameters", {})
        else:
            schema = lk_llm.utils.build_legacy_openai_schema(tool, internally_tagged=True)
            parameters = schema["parameters"]
        arguments: dict[str, Any] = placeholder(
            {**parameters, "type": "object"}, parameters.get("$defs", {})
        )
        if isinstance(tool, lk_llm.RawFunctionTool):
            jsonschema.validate(arguments, parameters)
        else:
            lk_llm.utils.function_arguments_to_pydantic_model(tool).model_validate(arguments)
    except (pydantic.ValidationError, jsonschema.ValidationError) as exc:
        if isinstance(exc, pydantic.ValidationError):
            where, why = exc.errors()[0]["loc"], exc.errors()[0]["msg"]
        else:
            where, why = tuple(exc.absolute_path), exc.message
        raise ValueError(
            f"`earful init` cannot write a call of the tool {name!r}: it has no value for the "
            f"argument {'.'.join(str(part) for part in where)!r} that the tool accepts ({why})"
        ) from exc
    except Exception as exc:
        raise ValueError(
            f"`earful init` cannot write a call of the tool {name!r}: it could not read the "
            f"tool's arguments ({type(exc).__name__}: {' '.join(str(exc).split())[:200]})"
        ) from exc
    return arguments


def _call(tools: list[Any]) -> tuple[str, dict[str, Any]]:
    """The first tool a call can be written for, and its arguments."""
    refused = []
    for tool in tools:
        try:
            return tool.info.name, _arguments(tool)
        except ValueError as exc:
            refused.append(exc)
    raise refused[0]


def scaffold(
    reference: str, *, scripted_turns: bool = True, writes: tuple[str, ...] = ()
) -> Scaffold:
    """The first test of the agent ``reference`` names, as ``module:Class``. Raises
    ``ValueError`` for a reference that does not name a class of agent."""
    module, name, agent = _resolve(reference)
    if scripted_turns is not True:
        raise CaseRefused(
            "Earful builds its own LiveKit session and cannot verify the application's "
            "turn detector. Pass --scripted-turns for silence-based turn detection."
        )
    needs = _needs(agent)
    offered = _tools(agent, needs)
    names = [tool.info.name for tool in offered]
    selected = select_writes(writes, names)
    tools = [tool for tool in offered if tool.info.name in selected]
    called, arguments = _call(tools) if tools else ("", {})
    scenario = snake(name)
    uses = ["Case", "Effect", "ScriptedModel", "UserSpeech"] if tools else None
    lines = [
        f'"""A first Earful test of {name}, written by `earful init`. Edit what is marked."""',
        "",
        f"from earful.livekit import {', '.join(uses or ['Case', 'ScriptedModel', 'UserSpeech'])}",
    ]
    if tools:
        lines += ["from earful.livekit import tool_failed, tool_succeeded, user_said"]
    lines += ["", f"from {module} import {name}", ""]

    if tools:
        lines += model_lines(called, arguments)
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
            f"def build() -> {name}:",
            f"    # {name} is built with: {', '.join(p.name for p in needs)}.",
            "    # Supply a stand-in for dependencies your test exercises.",
            f"    return {name}({given})",
            "",
            "",
        ]

    lines += [
        f"def {scenario}() -> Case:",
        "    return Case(",
        f"        name={literal(scenario)},",
        f"        agent={'build' if needs else name},",
        "        scripted_turns=True,",
    ]
    if tools:
        lines += effects_lines(selected)
    lines += [
        "        # What the user says, in seconds from the start.",
        "        speeches=[",
        '            UserSpeech(start=0.5, end=2.5, transcript="Please help me with this."),',
        "        ],",
        "        policy=model,",
        "    )",
        "",
        "",
        *tests_lines(scenario, ["A2", "A3", "L1"] if tools else ["L1"]),
    ]
    return Scaffold(f"test_{scenario}.py", "\n".join(lines) + "\n", tuple(names))


__all__ = ["Scaffold", "scaffold"]
