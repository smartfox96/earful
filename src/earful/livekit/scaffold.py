"""``earful init``: a first test for an agent, written from the agent's own function tools."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import re
from pathlib import Path
from typing import Any

import jsonschema
import livekit.agents as lk
import pydantic
from livekit.agents import llm as lk_llm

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
    snake,
    tests_lines,
)
from ..scripted.scaffold_target import FileTarget, entrypoint_kind
from . import seams
from .case import Case
from .config import _session_kwargs
from .options import agent_refusal
from .tools import iter_function_tools

_REFERENCE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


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
    if entrypoint_kind(target) == "livekit-agents" or seams.is_server_or_options(target):
        return module, name, target
    if not (inspect.isclass(target) and issubclass(target, lk.Agent)):
        raise ValueError(
            f"{reference} is not a class of agent (a subclass of livekit.agents.Agent), a "
            "LiveKit AgentServer/WorkerOptions, or an async entrypoint. `earful init` accepts "
            "`module:Class`, `module:function` or `path/to/file.py:name`"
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


def _tools(agent: type[lk.Agent], needs: list[inspect.Parameter]) -> tuple[list[Any], bool]:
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
        wrapper = agent_refusal(instance, session) is not None
        if wrapper and (reason := agent_refusal(instance, session, entrypoint=True)):
            raise ValueError(reason)
    finally:
        loop.close()
    for tool in found:
        if (reason := seams.toolset_refusal(tool)) is not None:
            raise ValueError(reason)
    tools = sorted(iter_function_tools(found), key=lambda t: t.info.name)
    for tool in tools:
        on_dup = seams.tool_on_duplicate(tool)
        if on_dup not in (None, "allow"):
            raise ValueError(
                f"tool {tool.info.name!r} sets on_duplicate={on_dup!r}, which Earful does not "
                "model; only on_duplicate='allow' is supported"
            )
    return tools, wrapper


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
    reference: str | FileTarget,
    *,
    writes: tuple[str, ...] = (),
    directory: Path = Path("."),
) -> Scaffold:
    """The first test of the agent ``reference`` names, as ``module:Class``. Raises
    ``ValueError`` for a reference that does not name a class of agent."""
    file = reference if isinstance(reference, FileTarget) else FileTarget.read(reference)
    if file is None:
        module, name, agent = _resolve(str(reference))
    else:
        module = None
        name, agent = file.name, file.target
        if (
            not (inspect.isclass(agent) and issubclass(agent, lk.Agent))
            and entrypoint_kind(agent) != "livekit-agents"
            and not seams.is_server_or_options(agent)
        ):
            raise ValueError(f"{name} must be a LiveKit Agent subclass or entrypoint")
    entry = inspect.iscoroutinefunction(agent) or seams.is_server_or_options(agent)
    detected_prewarm = (
        seams.find_module_prewarm(agent) if inspect.iscoroutinefunction(agent) else None
    )
    prewarm_name: str | None = None
    if detected_prewarm is not None:
        prewarm_name = next(
            (k for k, v in agent.__globals__.items() if v is detected_prewarm), None
        )
    needs: list[inspect.Parameter] = []
    wrapper = False
    if entry:
        from .harness import run_case

        discovered: dict[str, Any] = {}

        def collect(tool: Any) -> None:
            discovered[tool.info.name] = tool

        dry_boot(
            Case(
                name="init",
                entrypoint=agent,
                prewarm=detected_prewarm,
                policy=ScriptedModel().otherwise(say="Ok."),
                drain_delay=0.1,
                drain_timeout=2.0,
                allow_daemon_threads=True,
            ),
            run_case,
            collect,
            writes=bool(writes),
        )
        offered = [discovered[n] for n in sorted(discovered)]
    else:
        needs = _needs(agent)
        with VirtualEnv():
            offered, wrapper = _tools(agent, needs)
    names = [tool.info.name for tool in offered]
    selected = select_writes(writes, names)
    tools = [tool for tool in offered if tool.info.name in selected]
    called, arguments = _call(tools) if tools else ("", {})
    scenario = snake(name)
    if scenario == name:
        scenario += "_scenario"
    speech = "Turn" if entry or wrapper else "UserSpeech"
    uses = ["Case", "Effect", "ScriptedModel", speech] if tools else None
    bound = set(uses or ["Case", "ScriptedModel", speech]) | {
        "model",
        scenario,
        "REQUIRED",
        "test_the_conversation_as_written",
        "test_every_timing_and_fault_near_it",
    }
    if tools:
        bound |= {"tool_failed", "tool_succeeded", "user_said", "CALL"}
    if wrapper:
        bound |= {"AgentSession", "_entrypoint"}
    if needs:
        bound.add("build")
    ref = "_target" if name in bound else name
    prewarm_ref = (
        ("_prewarm" if prewarm_name in (bound | {ref}) else prewarm_name)
        if prewarm_name is not None
        else None
    )
    if file is None:
        imports = [
            f"from {module} import {name} as {ref}"
            if ref != name
            else f"from {module} import {name}"
        ]
        if prewarm_name is not None and prewarm_ref is not None:
            imports.append(
                f"from {module} import {prewarm_name} as {prewarm_ref}"
                if prewarm_ref != prewarm_name
                else f"from {module} import {prewarm_name}"
            )
    else:
        imports = list(file.imports(directory, alias=ref if ref != name else None))
        if prewarm_name is not None and prewarm_ref is not None:
            if imports and imports[-1].startswith("from "):
                prefix = imports[-1].partition(" import ")[0]
                imports.append(
                    f"{prefix} import {prewarm_name} as {prewarm_ref}"
                    if prewarm_ref != prewarm_name
                    else f"{prefix} import {prewarm_name}"
                )
            else:
                imports.append(f"{prewarm_ref} = {ref}.__globals__[{prewarm_name!r}]")
    lines = [
        f'"""A first Earful test of {name}, written by `earful init`. Edit what is marked."""',
        "",
        f"from earful.livekit import {', '.join(uses or ['Case', 'ScriptedModel', speech])}",
    ]
    if tools:
        lines += ["from earful.livekit import tool_failed, tool_succeeded, user_said"]
    if wrapper:
        lines += ["from livekit.agents import AgentSession"]
    lines += ["", *imports, ""]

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
            f"def build() -> {ref}:",
            f"    # {name} is built with: {', '.join(p.name for p in needs)}.",
            "    # Supply a stand-in for dependencies your test exercises.",
            f"    return {ref}({given})",
            "",
            "",
        ]

    if wrapper:
        lines += [
            "async def _entrypoint(ctx):",
            "    session = AgentSession()",
            f"    await session.start(agent={'build' if needs else ref}(), room=ctx.room)",
            "",
            "",
        ]
    lines += [
        f"def {scenario}() -> Case:",
        "    return Case(",
        f"        name={literal(scenario)},",
    ]
    if entry or wrapper:
        lines.append(f"        entrypoint={'_entrypoint' if wrapper else ref},")
        if prewarm_ref is not None and not wrapper:
            lines.append(f"        prewarm={prewarm_ref},")
    else:
        lines += [
            f"        agent={'build' if needs else ref},",
            "        scripted_turns=True,",
        ]
    if tools:
        lines += effects_lines(selected)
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
        *tests_lines(scenario, ["A2", "A3", "L1"] if tools else ["L1"]),
    ]
    return Scaffold(f"test_{snake(name)}.py", "\n".join(lines) + "\n", tuple(names))


__all__ = ["Scaffold", "scaffold"]
