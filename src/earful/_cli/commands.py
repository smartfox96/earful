"""Core verification subcommands: ``check``, ``run``, ``search``, and ``replay``."""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from typing import Any

from .. import __version__, _adapters
from ..core import bundle, schema, timeline
from ..core.checker import CONTRACTS, check
from ..core.checker.labels import labeled
from ..core.ledger import write_jsonl
from ..core.predicate import Predicate
from ..core.search import default_workers
from .common import (
    BROKEN,
    NO_VERDICT,
    OK,
    Refused,
    _asked,
    _bundle_name,
    _case,
    _in_us,
    _ledger,
    _required,
    _running,
    _scenario,
    _status,
)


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
    if args.ledger is not None and args.ledger.exists() and args.ledger.is_dir():
        raise Refused(f"--ledger needs a file path, got directory {args.ledger}")
    case = _case(args.case)
    adapter, source = _scenario(args.scenario)
    try:
        with _running(args.scenario), warnings.catch_warnings():
            warnings.filterwarnings("ignore", "declared but never applied")  # printed below
            result = adapter.run(source, data=case, seed=args.seed)
    except adapter.InvalidRun as exc:
        result = exc.result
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
    if args.ledger is not None:
        write_jsonl(result.events, args.ledger, normalized=True)
    return _status([report], allow, require)


def _search(args: argparse.Namespace) -> int:
    allow, require = _asked(args)
    keep = [Predicate.parse(rule) for rule in args.keep or []]
    for predicate in keep:
        if predicate.contract == "expect":
            raise Refused(
                "keep expect/<name> bundles in Python via explore(..., expect=[...]) and keep(...)"
            )
        try:
            bundle.check_bundle_predicate(predicate)
        except ValueError as exc:
            raise Refused(str(exc)) from exc
    if args.out is not None and not keep:
        raise Refused("--out needs --keep to name the bundles to write")
    if args.out is not None and args.out.exists() and not args.out.is_dir():
        raise Refused(f"--out needs a directory, got {args.out}")
    if args.stretch_ms is not None and not (args.pairs or args.preset == "thorough"):
        raise Refused("--stretch-ms needs --pairs or --thorough")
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
            random=args.random,
            words=not args.no_words,
            max_runs=args.max_runs,
            planned=lambda plan: print(f"earful: {plan}", file=sys.stderr),
            metamorphic=args.metamorphic,
            preset=args.preset,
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
        windows = {
            str(one.predicate): {
                "windows": [w.to_json() for w in one.windows],
                "unmeasured": one.unmeasured,
                "instants_only": one.instants_only,
            }
            for one in broken
            if not args.no_windows or one.predicate in keep
        }
        summary["found"] = {
            key: {**entry, **windows.get(key, {})} for key, entry in summary["found"].items()
        }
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
        print(f"{labeled(kept.predicate)}, kept on {made.get('name')} {made.get('version')}")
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
