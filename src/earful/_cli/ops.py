"""Diagnostic and scaffolding subcommands: ``diff``, ``crosscheck``, ``report``, and ``init``."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import inspect
import json
import keyword
import sys
from pathlib import Path
from typing import Any

from .. import _adapters
from .._diff_worker import diff_environments
from ..core import bundle, crosscheck, diff, html, schema, timeline
from ..core.ledger import write_jsonl
from ..scripted.scaffold_target import FileTarget, entrypoint_kind
from .common import (
    BROKEN,
    NO_VERDICT,
    OK,
    Refused,
    _case,
    _ledger,
    _outside,
    _running,
    _scenario,
)


def _record(args: argparse.Namespace) -> int:
    adapter, source = _scenario(args.scenario)
    try:
        with _running(args.scenario):
            written = adapter.record(
                source,
                args.output,
                model=args.model,
                base_url=args.base_url,
                api_key=args.api_key,
                seed=args.seed,
            )
    except adapter.InvalidRun as exc:
        print(str(exc), file=sys.stderr)
        return NO_VERDICT
    print(f"cassette   {written}")
    return OK


def _looks_like_file(target: str) -> bool:
    return target.endswith((".jsonl", ".json")) or "/" in target or "\\" in target


def _diff(args: argparse.Namespace) -> int:
    aspects = tuple(a.strip() for a in args.aspects.split(",") if a.strip())
    if not aspects:
        raise Refused(f"--aspects must not be empty; choose from {list(diff.DIFF_ASPECTS)}")
    unknown = sorted(set(aspects) - set(diff.DIFF_ASPECTS))
    if unknown:
        raise Refused(f"unknown diff aspects {unknown}; choose from {list(diff.DIFF_ASPECTS)}")
    variables = () if args.variables == "none" else tuple(args.variables.split(","))
    faults = (
        None
        if args.faults is None
        else ()
        if args.faults == "none"
        else tuple(args.faults.split(","))
    )
    if faults is None and args.fault_profile is None:
        faults = ()
    case = _case(args.case)

    if args.env_a or args.env_b:
        if not (args.env_a and args.env_b):
            raise Refused("earful diff requires both --env-a and --env-b for cross-venv diff")
        if args.other is not None:
            raise Refused("omit the second positional target when using --env-a and --env-b")
        result = diff_environments(
            args.target,
            args.env_a,
            args.env_b,
            case=case,
            seed=args.seed or 0,
            aspects=aspects,
            variables=variables,
            faults=faults,
            fault_profile=args.fault_profile,
            max_runs=args.max_runs,
            shrink=not args.no_shrink,
            random=args.random,
            workers=args.workers,
        )
    elif args.other is not None and (
        (Path(args.target).is_file() and Path(args.other).is_file())
        or _looks_like_file(args.target)
        or _looks_like_file(args.other)
    ):
        for path_str in (args.target, args.other):
            if _looks_like_file(path_str) and not Path(path_str).is_file():
                raise Refused(f"cannot read {path_str}: No such file or directory")
        events_a, events_b = _ledger(Path(args.target)), _ledger(Path(args.other))
        for path, events in ((args.target, events_a), (args.other, events_b)):
            if errors := schema.validate(events):
                raise Refused(f"{path}: {errors[0]}")
            if invalid := schema.validity(events):
                raise Refused(f"{path} is not a valid ledger: {invalid[0]}")
        found = diff.compare_ledgers(events_a, events_b, aspects=aspects)
        result = diff.DiffResult(
            diverged=bool(found),
            aspects=aspects,
            label_a=args.target,
            label_b=args.other,
            original_diverged=bool(found),
            differences=tuple(found),
            candidates_tried=1,
            runs_a=1,
            runs_b=1,
        )
    elif args.other is not None:
        adapter_a, source_a = _scenario(args.target)
        adapter_b, source_b = _scenario(args.other)
        if adapter_a is not adapter_b:
            raise Refused(
                "in-process diff requires both scenarios to use the same framework adapter"
            )
        result = adapter_a.diff(
            source_a,
            source_b,
            data=case,
            seed=args.seed,
            aspects=aspects,
            variables=variables,
            faults=faults,
            fault_profile=args.fault_profile,
            max_runs=args.max_runs,
            shrink=not args.no_shrink,
            random=args.random,
            workers=args.workers,
        )
    else:
        raise Refused(
            "provide either --env-a and --env-b for one scenario, or two scenarios/ledgers"
        )

    if args.json:
        print(json.dumps(result.to_json(), indent=2))
    else:
        print(result.describe())
    if result.errors:
        return NO_VERDICT
    return BROKEN if result.diverged else OK


def _crosscheck(args: argparse.Namespace) -> int:
    source = args.source
    if args.out is not None and args.out.exists() and not args.out.is_dir():
        raise Refused(f"--out needs a directory, got {args.out}")
    if args.case is not None and Path(source).is_dir():
        raise Refused("a bundle supplies its own case; omit --case")
    case = _case(args.case)
    if Path(args.source).is_dir():  # a kept failure: its reduced case
        kept = bundle.load(Path(args.source))
        case = kept.minimal
        _adapters.by_framework(kept.manifest["framework"]["name"])  # imports its adapter
        source = case["scenario"]
    reference = source
    adapter, source = _scenario(source)
    tolerance = crosscheck.Tolerance(time_us=args.tolerance_ms * 1000, words=args.words)
    try:
        with _running(reference):
            checked = adapter.cross_check(
                source, data=case, seed=args.seed, runs=args.runs, tolerance=tolerance
            )
    except adapter.InvalidRun as exc:
        print("the virtual run is not valid evidence, so there is nothing to compare with:")
        for reason in exc.reasons:
            print(f"    {reason}")
        return NO_VERDICT
    if args.json:
        print(json.dumps(checked.to_json(), indent=2))
    else:
        print("\n".join(checked.lines()))
        if args.out is not None:
            print(f"\nledgers    {args.out}")
    if args.out is not None:
        write_jsonl(checked.virtual, args.out / "virtual.ledger.jsonl", normalized=True)
        for number, events in enumerate(checked.real, 1):
            write_jsonl(events, args.out / f"real-{number}.ledger.jsonl", normalized=True)
    if checked.agrees:
        return OK
    return NO_VERDICT if checked.unusable else BROKEN


def _report(args: argparse.Namespace) -> int:
    kept = args.source.is_dir()
    if kept:
        try:
            events = bundle.load(args.source).ledger(args.which)
        except OSError as exc:
            raise Refused(f"cannot read the bundle in {args.source}: {exc.strerror}") from exc
    else:
        events = _ledger(args.source)
    if errors := schema.validate(events):
        raise Refused(f"{args.source}: {errors[0]}")
    as_page = args.format == "html" or (
        args.format is None
        and args.output is not None
        and args.output.suffix.lower() in (".html", ".htm")
    )
    if not as_page:
        written = timeline.text(events)
    elif kept:  # with what the bundle froze beside its ledger
        written = html.render_bundle(args.source, args.which)
    else:
        written = html.render(events, title=args.source.name)
    if args.output is None:
        sys.stdout.write(written)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(written, encoding="utf-8")
        print(f"report     {args.output}")
    return OK  # the report was written; what it says is not this command's status


def _ignored(directory: Path) -> str | None:
    # Adds ``.earful/`` to ``.gitignore`` where there is one or the directory is under git.
    listing = directory / ".gitignore"
    if listing.exists():
        text = listing.read_text(encoding="utf-8")
        if any(line.strip() in (".earful", ".earful/") for line in text.splitlines()):
            return None
        separator = "" if not text or text.endswith("\n") else "\n"
        listing.write_text(f"{text}{separator}.earful/\n", encoding="utf-8")
        return "added to .gitignore"
    if (directory / ".git").exists():
        listing.write_text(".earful/\n", encoding="utf-8")
        return ".gitignore written"
    return None


def _named(reference: str) -> Any:
    """What ``module:name`` names, or None where it names nothing: the scaffold then says why."""
    module, _, name = reference.partition(":")
    if not module or not name:
        return None
    try:
        mod = importlib.import_module(module)
    except ImportError as exc:
        raise Refused(f"cannot import module {module!r} for {reference!r}: {exc}") from exc
    except Exception as exc:
        where = _outside(exc)
        if where is None:
            raise
        said = exc.msg if isinstance(exc, SyntaxError) else str(exc)
        raise Refused(
            f"cannot import module {module!r} for {reference!r}: "
            f"{type(exc).__name__}: {said} ({where})"
        ) from exc
    try:
        return getattr(mod, name)
    except (AttributeError, ValueError):
        return None


def _init(args: argparse.Namespace) -> int:
    # A livekit-agents agent is a class; a Pipecat bot is the function that sets it up.
    left, separator, right = args.agent.partition(":")
    if not separator or not left or not right:
        raise Refused(f"{args.agent!r} is named as module:Class, module:function, or file.py:name")
    file = FileTarget.read(args.agent)
    if file is not None:
        named = file.target
    else:
        if not all(part.isidentifier() and not keyword.iskeyword(part) for part in left.split(".")):
            raise Refused(f"{left!r} is not a Python module name; use an importable dotted name")
        if keyword.iskeyword(right):
            raise Refused("the object name is a Python keyword and cannot appear in an import")
        named = _named(args.agent)
    bot = named is not None and not inspect.isclass(named) and callable(named)
    if entrypoint_kind(named) == "livekit-agents":
        bot = False
    try:
        framework = "pipecat-ai" if bot else "livekit-agents"
        scaffold = _adapters.by_framework(framework).ports.scaffold
    except ImportError as exc:
        if bot:
            raise Refused(
                f"{args.agent} is not a class of agent (a subclass of livekit.agents.Agent). "
                "As a function it would be a Pipecat bot or entrypoint, and pipecat-ai is not "
                'installed. Install it with: pip install "earful[pipecat]"'
            ) from exc
        if importlib.util.find_spec("livekit") is None or (
            isinstance(exc.name, str) and exc.name.split(".")[0] == "livekit"
        ):
            raise Refused(
                f"{args.agent} needs livekit-agents, which is not installed. Install it with: "
                'pip install "earful[livekit]"'
            ) from exc
        if named is not None:
            raise Refused(
                f"{args.agent} must be a LiveKit Agent/entrypoint or a Pipecat bot/entrypoint"
            ) from exc
        raise Refused(
            f"{args.agent} needs livekit-agents, which is not installed. Install it with: "
            'pip install "earful[livekit]"'
        ) from exc

    made = scaffold(
        file or args.agent, writes=tuple(args.write), directory=Path(args.output or ".").parent
    )
    target: Path = args.output or Path(made.filename)
    if target.exists():
        raise Refused(f"{target} is already there; move it, or name another file with -o")
    try:
        with target.open("x", encoding="utf-8") as stream:
            stream.write(made.source)
    except OSError as exc:
        raise Refused(f"cannot write {target}: {exc.strerror or exc}") from exc
    print(f"wrote      {target}")
    print(f"{made.noun:<11}{', '.join(made.tools) or 'none visible'}")
    print("           only registrations visible during setup are listed")
    if args.write:
        print(f"writes     {', '.join(dict.fromkeys(args.write))}")
    done = _ignored(Path.cwd())
    if done:
        print(f"ignored    .earful/ ({done})")
    print(f"next       pytest {target}")
    if args.write:
        print("           its search fails (A2) while a write has no idempotency key declared;")
        print("           the file says where to declare one")
    return OK
