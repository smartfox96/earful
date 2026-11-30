"""The ``earful`` command.
Exit status: 0 nothing broke, 1 a rule broke, 2 the command was refused, 3 no verdict."""

from __future__ import annotations

import argparse
import contextlib
import importlib
import inspect
import json
import keyword
import os
import sys
import sysconfig
import traceback
import warnings
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

from . import __version__, _adapters
from ._diff_worker import diff_environments
from .core import bundle, crosscheck, diff, html, schema, timeline
from .core import case as cases
from .core.checker import CONTRACTS, Report, check
from .core.checker.report import RULES, allowed, required
from .core.ledger import read_jsonl, write_jsonl
from .core.outcome import reports_outcome
from .core.predicate import Predicate
from .core.search import CaseRefused, default_workers

OK, BROKEN, REFUSED, NO_VERDICT = 0, 1, 2, 3
_PACKAGE = Path(__file__).resolve().parent
# The standard library and the installed packages: code there is not the scenario's.
_INSTALLED = tuple(
    {
        Path(sysconfig.get_path(name)).resolve()
        for name in ("stdlib", "platstdlib", "purelib", "platlib")
    }
)


class Refused(Exception):
    """The command cannot be carried out as asked. Its text is what the user is told."""


def _scenario_path() -> None:
    # The installed script would not otherwise find a scenario's module in this directory.
    here = os.getcwd()
    if here not in sys.path:
        sys.path.insert(0, here)


def _outside(exc: BaseException) -> str | None:
    """Where code that is not Earful's raised ``exc``, as ``file, line N``, or None."""
    if isinstance(exc, SyntaxError):
        return f"{Path(exc.filename or '?').name}, line {exc.lineno}"
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames or Path(frames[-1].filename).resolve().is_relative_to(_PACKAGE):
        return None
    return f"{Path(frames[-1].filename).name}, line {frames[-1].lineno}"


def _scenario(reference: str) -> tuple[Any, Any]:
    """The adapter and the scenario ``reference`` names, with its first case built."""
    try:
        return _adapters.select(reference)
    except (CaseRefused, ImportError):
        raise
    except Exception as exc:
        # The module and its function are the author's code. Earful's own crash is raised.
        where = _outside(exc)
        if where is None:
            raise
        said = exc.msg if isinstance(exc, SyntaxError) else str(exc)
        raise Refused(
            f"scenario {reference!r} could not be built: {type(exc).__name__}: {said} ({where})"
        ) from exc


def _in_the_scenario(exc: BaseException) -> str | None:
    """The innermost line of the scenario's own code under ``exc``, unless Earful raised it."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames or Path(frames[-1].filename).resolve().is_relative_to(_PACKAGE):
        return None
    for frame in reversed(frames):
        path = Path(frame.filename).resolve()
        ours = frame.filename.startswith("<") or path.is_relative_to(_PACKAGE)
        if not ours and not any(path.is_relative_to(home) for home in _INSTALLED):
            return f"{path.name}, line {frame.lineno}"
    return None


@contextlib.contextmanager
def _running(reference: str) -> Iterator[None]:
    """A crash of the scenario's own code during a run is a refusal. Any other is raised."""
    try:
        yield
    except Exception as exc:
        where = _in_the_scenario(exc)
        if where is None:
            raise
        raise Refused(
            f"scenario {reference!r} could not be run: {type(exc).__name__}: {exc} ({where})"
        ) from exc


def _ledger(path: Path) -> list[dict[str, Any]]:
    try:
        events = read_jsonl(path)
    except OSError as exc:
        raise Refused(f"cannot read {path}: {exc.strerror}") from exc
    except ValueError as exc:  # not JSON, or not ASCII
        raise Refused(f"{path} is not a ledger file: {exc}") from exc
    if not all(isinstance(event, dict) for event in events):
        raise Refused(f"{path} is not a ledger file: a line is not a JSON object")
    if any(not isinstance(event.get("schema"), str) for event in events):
        raise Refused(f"{path} is not a ledger file: schema must be a string")
    return events


def _case(path: Path | None) -> cases.Case | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text())
    except OSError as exc:
        raise Refused(f"cannot read {path}: {exc.strerror}") from exc
    except ValueError as exc:
        raise Refused(f"{path} is not a case file: {exc}") from exc
    errors = cases.validate(data)
    if errors:
        raise Refused(f"{path} is not an earful.case/1 document: " + "; ".join(errors))
    return dict(data)


def _status(reports: Sequence[Report], allow: set[str], require: list[str]) -> int:
    return reports_outcome(reports, allow, require).status


def _asked(args: argparse.Namespace) -> tuple[set[str], list[str]]:
    """What ``--allow`` and ``--require`` name, checked before anything runs."""
    return allowed(args.allow or ()), required(args.require or ())


def _required(report: Report, require: list[str]) -> list[str]:
    return [f"required   {contract} {why}" for contract, why in report.unjudged(require).items()]


def _check(args: argparse.Namespace) -> int:
    allow, require = _asked(args)
    reports = []
    for path in args.ledger:
        events = _ledger(path)
        if events and not args.json and (reason := schema.refused(events)):
            raise Refused(f"{path.name}: {reason}")
        report = check(events)
        reports.append(report)
        if args.json:
            print(json.dumps({"ledger": path.name, **report.to_json()}))
            continue
        print(f"== {path.name}")
        for line in (*report.lines(measures=args.measures), *_required(report, require)):
            print(f"   {line}")
    return _status(reports, allow, require)


def _run(args: argparse.Namespace) -> int:
    allow, require = _asked(args)
    case = _case(args.case)
    adapter, source = _scenario(args.scenario)
    try:
        with _running(args.scenario), warnings.catch_warnings():
            warnings.filterwarnings("ignore", "declared but never applied")  # printed below
            result = adapter.run(source, data=case, seed=args.seed)
    except adapter.InvalidRun as exc:
        result = exc.result
    if args.ledger is not None:
        write_jsonl(result.events, args.ledger, normalized=True)
    report = result.report
    if args.json:
        summary = {"case": result.case, "hash": result.hash, **report.to_json()}
        print(json.dumps({**summary, "unapplied": list(report.unapplied)}))
    else:
        unjudged = _required(report, require)
        print("\n".join([*timeline.heading(result.events), "", *report.lines()]))
        if unjudged:
            print("\n" + "\n".join(unjudged))
        if args.ledger is not None:
            print(f"\nledger     {args.ledger}")
    return _status([report], allow, require)


def _search(args: argparse.Namespace) -> int:
    allow, require = _asked(args)
    keep = [Predicate.parse(rule) for rule in args.keep or []]
    if args.out is not None and not keep:
        raise Refused("--out needs --keep to name the bundles to write")
    if args.out is not None and args.out.exists() and not args.out.is_dir():
        raise Refused(f"--out needs a directory, got {args.out}")
    if args.stretch_ms is not None and not args.pairs:
        raise Refused("--stretch-ms needs --pairs")
    if keep and args.out is None:
        raise Refused("--keep needs --out, the directory to write bundles to")
    faults = (
        None
        if args.faults is None
        else ()
        if args.faults == "none"
        else tuple(args.faults.split(","))
    )
    case = _case(args.case)

    adapter, source = _scenario(args.scenario)

    def search(workers: int) -> Any:
        return adapter.explore(
            source,
            data=case,
            seed=args.seed,
            workers=workers,
            variables=() if args.variables == "none" else tuple(args.variables.split(",")),
            faults=faults,
            fault_profile=args.fault_profile,
            pairs=args.pairs,
            profiles=args.profiles,
            words=not args.no_words,
            max_runs=args.max_runs,
            planned=lambda plan: print(f"earful: {plan}", file=sys.stderr),
            metamorphic=args.metamorphic,
            **_in_us(
                delay_limit_us=args.delay_limit_ms, wait_us=args.wait_ms, stretch_us=args.stretch_ms
            ),
        )

    try:
        found = search(default_workers() if args.workers is None else args.workers)
    except adapter.WorkersUnavailable as exc:
        if args.workers is not None:  # asked for by number: say so, do not do otherwise
            raise Refused(str(exc)) from exc
        print(f"earful: {exc}. Searching in this process.", file=sys.stderr)
        found = search(0)
    # A rule that is kept is measured whatever else is: its reduction starts from there.
    broken = found.breaks(windows=keep if args.no_windows else True)
    kept: dict[str, Any] = {}
    not_kept: dict[str, str] = {}  # rule -> why its bundle could not be written
    function = args.scenario.rpartition(":")[2]
    release = (found.runner.ledger(found.case) or [{}])[0].get("data", {}).get("framework", {})
    for predicate in keep:
        if not any(one.predicate == predicate for one in broken):
            continue
        directory = args.out / _bundle_name(release, function, predicate)
        try:
            manifest = adapter.keep(found, predicate, directory).manifest
        except ValueError as exc:  # what was found is still printed
            not_kept[str(predicate)] = str(exc)
            continue
        kept[str(predicate)] = {
            "directory": str(directory),
            "speeches": [manifest["original"]["speeches"], manifest["minimal"]["speeches"]],
            "delays": [manifest["original"]["delays"], manifest["minimal"]["delays"]],
            "faults": [manifest["original"]["faults"], manifest["minimal"]["faults"]],
            "reduction": manifest["reduction"],
            "windows": manifest["windows"],
            "replay": manifest["replay"],
        }

    unjudged = found.unjudged(require)
    if args.json:
        summary = {"scenario": args.scenario, **found.summary(), "coverage": found.coverage()}
        summary["unjudged"] = unjudged
        for one in broken:
            if not args.no_windows or one.predicate in keep:
                entry = summary["found"][str(one.predicate)]
                entry["windows"] = [w.to_json() for w in one.windows]
                entry["unmeasured"] = one.unmeasured
                entry["instants_only"] = one.instants_only
        summary["bundles"] = kept
        summary["not_kept"] = not_kept
        print(json.dumps(summary, indent=2))
    else:
        print(found.describe(broken, unjudged, allow=allow))
        unmeasured = [str(one.predicate) for one in broken if one.predicate not in keep]
        if args.no_windows and unmeasured:
            print(
                "\nnot measured, so counted even if they break only at single instants: "
                + ", ".join(unmeasured)
            )
        for rule, entry in kept.items():
            runs = entry["reduction"]["runs"]
            print(f"\nkept {rule} in {entry['directory']}, reduced in {runs} more run(s)")
        for rule, why in not_kept.items():
            print(f"\nnot kept {rule}: {why}")
        missing = [str(p) for p in keep if str(p) not in kept and str(p) not in not_kept]
        if missing:
            print(f"\nnot kept, since no case broke them: {', '.join(missing)}")
    return found.decision(broken, unjudged, allow).status


def _in_us(**given_ms: int | None) -> dict[str, int]:
    """The options given in milliseconds, in microseconds; those left out are not passed."""
    return {name: ms * 1000 for name, ms in given_ms.items() if ms is not None}


# What the directory of a kept bundle begins with, for each framework.
_SHORT = {"livekit-agents": "lk", "pipecat-ai": "pc"}


def _bundle_name(framework: dict[str, str], function: str, predicate: Predicate) -> str:
    rule = f"{predicate.contract}-{predicate.rule}".replace(" ", "-")
    return f"{_SHORT[framework['name']]}-{framework['version']}.{function}.{rule}"


def _replay(args: argparse.Namespace) -> int:
    kept = bundle.load(args.bundle)
    adapter = _adapters.by_framework(kept.manifest["framework"]["name"])
    _scenario(kept.minimal["scenario"])  # refused here if its code cannot build a case
    with _running(kept.minimal["scenario"]):
        result = adapter.replay(kept, repeats=args.repeats)
    kept_with = kept.manifest["environment"].get("earful")
    outcome = {
        "predicate": str(kept.predicate),
        "made_on": kept.manifest["framework"],
        "replayed_on": result.framework,
        "kept_with_earful": kept_with,
        "replayed_with_earful": __version__,
        "kept_under_contracts": kept.manifest["formats"]["contracts"],
        "judged_by_contracts": CONTRACTS,
        "judged": result.judged,
        "reproduced": result.reproduced,
        "clean": result.clean,
        "contract_outcomes": list(result.outcomes),
        "contract_codes": list(result.codes),
        "other_rules_broken": list(result.others),
        "other_evidence_lost": list(result.other_losses),
        "repeatable": result.repeatable,
        "identical_to_recorded": result.identical,
        "scenario_code_changed": result.scenario_changed,
        "unverified": list(result.unverified),
        "invalid": list(result.invalid),
        "unapplied": list(result.unapplied),
    }
    if result.session_scope:
        outcome["session_scope"] = result.session_scope
    if args.json:
        print(json.dumps(outcome, indent=2))
    else:
        made, on = kept.manifest["framework"], result.framework
        if result.reproduced:
            breaks = "yes"
        elif not result.judged:
            breaks = "not judged"
        else:
            breaks = "in some runs" if result.broke else "no"
        gave = ["not valid evidence" if one is None else one for one in result.outcomes]
        print(f"{kept.predicate}, kept on {made.get('name')} {made.get('version')}")
        if made.get("support") == "untested":
            print("The recorded failure was kept on an untested framework release.")
        print(f"replayed {args.repeats} times on {on.get('name')} {on.get('version')}")
        if result.session_scope:
            print(result.session_scope)
        for line in result.unapplied:
            print(f"  unapplied             {line}")
        if kept.predicate.lost:
            print(f"  loses the evidence    {breaks}")
        else:
            print(f"  breaks the rule       {breaks}")
        contract = f"{kept.predicate.contract} gave"
        why = f" ({', '.join(result.codes)})" if result.codes else ""
        print(f"  {contract:<22}{gave[0] if len(set(gave)) == 1 else ', '.join(gave)}{why}")
        if result.others:
            print(f"  other rules broken    {', '.join(result.others)}")
        if result.other_losses:
            print(f"  other evidence lost   {', '.join(result.other_losses)}")
        print(f"  every run the same    {'yes' if result.repeatable else 'no'}")
        print(f"  the ledger recorded   {'yes' if result.identical else 'no'}")
        changed = {None: "not known", True: "yes", False: "no"}[result.scenario_changed]
        print(f"  scenario code changed {changed}")
        if result.unverified:
            files = " and ".join(result.unverified)
            print(f"  not verified: {files} (the manifest records no digest of them)")
        if kept_with not in (None, __version__):
            print(f"  kept with Earful {kept_with}, replayed with Earful {__version__}")
        if outcome["kept_under_contracts"] != CONTRACTS:
            print(f"  kept under {outcome['kept_under_contracts']}, judged here by {CONTRACTS}")
        for reason in result.invalid:
            print(f"  invalid: {reason}")
    if not result.judged or not result.repeatable:
        return NO_VERDICT
    if args.expect is None:
        return OK
    expected = result.reproduced if args.expect == "reproduced" else result.clean
    return OK if expected else BROKEN


def _diff(args: argparse.Namespace) -> int:
    aspects = tuple(a.strip() for a in args.aspects.split(",") if a.strip())
    unknown = sorted(set(aspects) - set(diff.DIFF_ASPECTS))
    if unknown:
        raise Refused(f"unknown diff aspects {unknown}; choose from {list(diff.DIFF_ASPECTS)}")
    variables = () if args.variables == "none" else tuple(args.variables.split(","))
    faults = () if args.faults in (None, "none") else tuple(args.faults.split(","))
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
            max_runs=args.max_runs,
            shrink=not args.no_shrink,
        )
    elif args.other is not None and Path(args.target).is_file() and Path(args.other).is_file():
        events_a, events_b = _ledger(Path(args.target)), _ledger(Path(args.other))
        for path, events in ((args.target, events_a), (args.other, events_b)):
            if errors := schema.validate(events):
                raise Refused(f"{path}: {errors[0]}")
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
            max_runs=args.max_runs,
            shrink=not args.no_shrink,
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
    if args.out is not None:
        write_jsonl(checked.virtual, args.out / "virtual.ledger.jsonl", normalized=True)
        for number, events in enumerate(checked.real, 1):
            write_jsonl(events, args.out / f"real-{number}.ledger.jsonl", normalized=True)
    if args.json:
        print(json.dumps(checked.to_json(), indent=2))
    else:
        print("\n".join(checked.lines()))
        if args.out is not None:
            print(f"\nledgers    {args.out}")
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
    try:
        return getattr(importlib.import_module(module), name) if module and name else None
    except ImportError as exc:
        raise Refused(f"cannot import module {module!r} for {reference!r}: {exc}") from exc
    except (AttributeError, ValueError):
        return None


def _init(args: argparse.Namespace) -> int:
    # A livekit-agents agent is a class; a Pipecat bot is the function that sets it up.
    module, separator, _ = args.agent.partition(":")
    if separator and not all(
        part.isidentifier() and not keyword.iskeyword(part) for part in module.split(".")
    ):
        raise Refused(f"{module!r} is not a Python module name; use an importable dotted name")
    if separator and keyword.iskeyword(args.agent.partition(":")[2]):
        raise Refused("the object name is a Python keyword and cannot appear in an import")
    named = _named(args.agent)
    bot = named is not None and not inspect.isclass(named) and callable(named)
    try:
        framework = "pipecat-ai" if bot else "livekit-agents"
        scaffold = _adapters.by_framework(framework).ports.scaffold
    except ImportError as exc:
        if bot:
            raise Refused(
                f"{args.agent} is not a class of agent (a subclass of livekit.agents.Agent). "
                "As a function it would be a Pipecat bot, and pipecat-ai is not installed. "
                'Install it with: pip install "earful[pipecat]"'
            ) from exc
        if named is not None:
            raise Refused(
                f"{args.agent} must be a LiveKit Agent subclass or a Pipecat bot function"
            ) from exc
        raise Refused(
            f"{args.agent} needs livekit-agents, which is not installed. Install it with: "
            'pip install "earful[livekit]"'
        ) from exc

    if bot and args.scripted_turns:
        raise Refused("--scripted-turns applies to LiveKit agent classes")
    made = scaffold(args.agent, writes=tuple(args.write))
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="earful",
        description="Deterministic regression tests for real-time voice agents.",
        epilog="Exit status: 0 nothing broke; 1 a contract rule broke; 2 the command could "
        "not be carried out; 3 no verdict (a run was not valid evidence, or did not repeat).",
    )
    parser.add_argument("--version", action="version", version=f"earful {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, run: Callable[[argparse.Namespace], int], help: str) -> Any:
        sub = commands.add_parser(name, help=help, description=help)
        sub.set_defaults(run=run)
        return sub

    def allow(sub: Any, required_of: str) -> None:
        sub.add_argument(
            "--allow",
            action="append",
            metavar="CONTRACT/RULE",
            help="a rule that may break without failing the command (repeatable)",
        )
        sub.add_argument(
            "--require",
            action="append",
            metavar="CONTRACT",
            help=f"a contract, one of {', '.join(RULES)}, that {required_of} must get a pass "
            "or a fail for; unobservable or not exercised then exits 3 (repeatable)",
        )

    def scenario(sub: Any) -> None:
        sub.add_argument("scenario", metavar="SCENARIO", help="module:function")
        sub.add_argument("--case", type=Path, metavar="FILE", help="a saved case (earful.case/1)")
        sub.add_argument(
            "--seed", type=int, help="seed of the run (default 0, or the one --case holds)"
        )

    sub = command(
        "init",
        _init,
        "Write a first test for a livekit-agents agent class or a Pipecat bot function, "
        "from its own tools.",
    )
    sub.add_argument(
        "agent",
        metavar="AGENT",
        help="module:Class for a LiveKit agent or module:function for a Pipecat bot",
    )
    sub.add_argument(
        "--write",
        action="append",
        default=[],
        metavar="TOOL",
        help="declare this tool a durable write in the generated test (repeatable)",
    )
    sub.add_argument(
        "--scripted-turns",
        action="store_true",
        help="test a LiveKit agent with scripted providers and silence-based turn detection",
    )
    sub.add_argument(
        "-o", "--output", type=Path, metavar="FILE", help="write here, not test_<agent>.py"
    )

    sub = command("check", _check, "Print the verdicts for recorded ledgers.")
    sub.add_argument("ledger", nargs="+", type=Path, metavar="LEDGER")
    sub.add_argument("--json", action="store_true", help="one JSON report per ledger")
    sub.add_argument("--measures", action="store_true", help="what each verdict measured")
    allow(sub, "each ledger")

    sub = command("run", _run, "Run a scenario once and print its verdicts.")
    scenario(sub)
    sub.add_argument("--ledger", type=Path, metavar="FILE", help="write the ledger here")
    sub.add_argument("--json", action="store_true", help="the report as JSON")
    allow(sub, "the run")

    sub = command(
        "search", _search, "Search a scenario for the timings and faults that break a contract."
    )
    scenario(sub)
    sub.add_argument(
        "--variables",
        default=",".join(("speech.position", *cases.DELAY_KINDS, cases.HANGUP)),
        metavar="A,B",
        help="kinds of time to move (default: speech.position, every provider delay and "
        'user.hangup; speech.end and speech.stt_delay can be added; "none" for none)',
    )
    sub.add_argument(
        "--faults",
        default=None,
        metavar="A,B",
        help='faults to add (default: backend faults, or --fault-profile; "none" for none)',
    )
    sub.add_argument(
        "--fault-profile",
        choices=tuple(cases.FAULT_PROFILES),
        default=None,
        help="named fault set: backend (default), providers, or all",
    )
    sub.add_argument(
        "--metamorphic",
        action="store_true",
        help="also run zero-config metamorphic sweeps (noise invariance, keyed retry idempotency)",
    )
    sub.add_argument(
        "--pairs",
        action="store_true",
        help="also move every speech and the hangup with each fault and each stretched "
        "delay in place, and add faults to two writes at once",
    )
    sub.add_argument(
        "--profiles", type=int, default=0, metavar="N", help="seeded provider-timing profiles"
    )
    sub.add_argument(
        "--no-words", action="store_true", help="the end of a played word is not a boundary"
    )
    sub.add_argument(
        "--max-runs",
        type=int,
        metavar="N",
        help="stop after N runs. A search cut short is incomplete and exits 3 unless a rule broke",
    )
    sub.add_argument(
        "--wait-ms",
        type=int,
        metavar="MS",
        help="how long the caller of a faulted write waits (default 1000)",
    )
    sub.add_argument(
        "--stretch-ms",
        type=int,
        metavar="MS",
        help="how long --pairs makes a slow write or generation (default 1500)",
    )
    sub.add_argument(
        "--delay-limit-ms",
        type=int,
        metavar="MS",
        help="the longest a delay or a wait is made (default 10000)",
    )
    sub.add_argument(
        "--no-windows",
        action="store_true",
        help="do not measure how wide each failure is (a kept one is still measured). A "
        "rule that breaks only at single instants then counts as broken",
    )
    sub.add_argument(
        "--keep",
        action="append",
        metavar="CONTRACT/RULE",
        help="reduce a case that breaks this rule and write it as a bundle (repeatable)",
    )
    sub.add_argument("--out", type=Path, metavar="DIR", help="where bundles go")
    sub.add_argument(
        "--workers",
        type=int,
        metavar="N",
        help="worker processes (default: one per processor or what EARFUL_WORKERS says, "
        "or this process where worker processes cannot be started; 0 runs in this process)",
    )
    sub.add_argument("--json", action="store_true", help="the whole result as JSON")
    allow(sub, "the case as given")

    sub = command("replay", _replay, "Run a kept failure's reduced case again.")
    sub.add_argument("bundle", type=Path, metavar="BUNDLE_DIR")
    sub.add_argument("--repeats", type=int, default=3, metavar="N", help="runs (default 3)")
    sub.add_argument(
        "--expect",
        choices=("reproduced", "clean"),
        help="fail unless the rule still breaks (reproduced) or no longer does (clean)",
    )
    sub.add_argument("--json", action="store_true", help="the outcome as JSON")

    sub = command(
        "crosscheck",
        _crosscheck,
        "Run a case once on the virtual clock and again on the real clock, with nothing "
        "patched, and say whether the real-clock runs agree with the virtual one.",
    )
    sub.add_argument(
        "source", metavar="SCENARIO|BUNDLE_DIR", help="module:function, or a kept failure"
    )
    sub.add_argument("--case", type=Path, metavar="FILE", help="a saved case (earful.case/1)")
    sub.add_argument(
        "--seed", type=int, help="seed of the runs (default 0, or the one the case holds)"
    )
    sub.add_argument("--runs", type=int, default=3, metavar="N", help="real-clock runs (default 3)")
    sub.add_argument(
        "--tolerance-ms",
        type=int,
        default=100,
        metavar="MS",
        help="how far an event may be from its virtual time (default 100)",
    )
    sub.add_argument(
        "--words",
        type=int,
        default=1,
        metavar="N",
        help="words a segment that was cut short may differ by (default 1)",
    )
    sub.add_argument("--out", type=Path, metavar="DIR", help="write every run's ledger here")
    sub.add_argument("--json", action="store_true", help="the result as JSON")

    sub = command(
        "diff",
        _diff,
        "Compare two implementations, two Python environments, or two recorded ledgers "
        "and shrink any behavioral divergence.",
    )
    sub.add_argument("target", metavar="SCENARIO|LEDGER_A", help="scenario or first ledger")
    sub.add_argument(
        "other",
        nargs="?",
        default=None,
        metavar="SCENARIO_B|LEDGER_B",
        help="second scenario or second ledger (omit when using --env-a/--env-b)",
    )
    sub.add_argument("--env-a", type=Path, metavar="PYTHON", help="first Python interpreter")
    sub.add_argument("--env-b", type=Path, metavar="PYTHON", help="second Python interpreter")
    sub.add_argument("--case", type=Path, metavar="FILE", help="a saved case (earful.case/1)")
    sub.add_argument("--seed", type=int, help="seed of the runs (default 0)")
    sub.add_argument(
        "--aspects",
        default="effects",
        metavar="A,B",
        help=f"aspects to compare (default: effects; choose from {', '.join(diff.DIFF_ASPECTS)})",
    )
    sub.add_argument(
        "--variables",
        default=",".join(("speech.position", *cases.DELAY_KINDS, cases.HANGUP)),
        metavar="A,B",
        help=(
            "kinds of time to search (default: speech.position, provider delays, "
            'user.hangup; "none" for none)'
        ),
    )
    sub.add_argument(
        "--faults",
        default="none",
        metavar="A,B",
        help='faults to inject during search (default: "none")',
    )
    sub.add_argument("--max-runs", type=int, metavar="N", help="maximum runs per side")
    sub.add_argument(
        "--no-shrink", action="store_true", help="do not shrink a discovered divergence"
    )
    sub.add_argument("--json", action="store_true", help="the result as JSON")

    sub = command(
        "report",
        _report,
        "Draw a run as one HTML page (a timeline, the verdicts and every event), or write "
        "it out as text.",
    )
    sub.add_argument("source", type=Path, metavar="LEDGER|BUNDLE_DIR")
    sub.add_argument(
        "--which",
        choices=tuple(bundle.FILES),
        default="minimal",
        help="for a bundle: the reduced case or the one first found (default minimal)",
    )
    sub.add_argument("-o", "--output", type=Path, metavar="FILE", help="write here, not stdout")
    sub.add_argument(
        "--format",
        choices=("html", "text"),
        help="default: html for an output file named .html, text otherwise",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if argv is None:
        os.environ.setdefault("LOGURU_LEVEL", "WARNING")
    args = _parser().parse_args(argv)
    try:
        if args.run in (_init, _run, _search, _replay, _crosscheck, _diff):
            _scenario_path()
        return int(args.run(args))
    except SystemExit as exc:
        print(f"earful: scenario called sys.exit({exc.code!r})", file=sys.stderr)
    except (Refused, ImportError, OSError, ValueError) as exc:
        reason = " ".join(str(exc).splitlines())
        print(f"earful: {reason}", file=sys.stderr)
    return REFUSED


__all__ = ["BROKEN", "NO_VERDICT", "OK", "REFUSED", "main"]
