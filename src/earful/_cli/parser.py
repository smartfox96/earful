"""Argument parser construction and ``main`` entry point for ``earful``."""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .. import __version__
from ..core import bundle, diff
from ..core import case as cases
from ..core.checker.report import RULES
from ..core.errors import safe_str
from ..scripted import patches
from .commands import _check, _replay, _run, _search
from .common import INTERNAL, REFUSED, Refused, _scenario_path
from .ops import _crosscheck, _diff, _init, _record, _report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="earful",
        description="Deterministic regression tests for real-time voice agents.",
        epilog="Exit status: 0 nothing broke; 1 a contract rule broke; 2 the command could "
        "not be carried out; 3 no verdict (a run was not valid evidence, or did not repeat); "
        "4 an internal error in Earful.",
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
        "Write a first test for a LiveKit agent/entrypoint or a Pipecat bot/entrypoint, "
        "from its own tools.",
    )
    sub.add_argument(
        "agent",
        metavar="AGENT",
        help="module:Class, module:function, or path/to/file.py:name "
        "(LiveKit agent/entrypoint or Pipecat bot/entrypoint)",
    )
    sub.add_argument(
        "--write",
        action="append",
        default=[],
        metavar="TOOL",
        help="declare this tool a durable write in the generated test (repeatable)",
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

    sub = command("record", _record, "Record live model replies in a replayable cassette.")
    sub.add_argument("scenario", metavar="SCENARIO", help="module:function")
    sub.add_argument("-o", "--output", type=Path, metavar="FILE", help="write the cassette here")
    sub.add_argument("--model", default="gpt-4o-mini", metavar="MODEL", help="model to record")
    sub.add_argument("--base-url", metavar="URL", help="OpenAI-compatible API base URL")
    sub.add_argument("--api-key", metavar="KEY", help="API key (defaults to OPENAI_API_KEY)")
    sub.add_argument("--seed", type=int, metavar="N", help="seed of the run (default 0)")

    sub = command(
        "search", _search, "Search a scenario for the timings and faults that break a contract."
    )
    scenario(sub)
    preset = sub.add_mutually_exclusive_group()
    preset.add_argument(
        "--quick",
        action="store_const",
        dest="preset",
        const="quick",
        help="place at exact transitions and skip word ends",
    )
    preset.add_argument(
        "--thorough",
        action="store_const",
        dest="preset",
        const="thorough",
        help="try pairs and use all five offsets at word ends",
    )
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
        help="named fault set: backend (default), providers, lifecycle, or all",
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
        "--random",
        type=int,
        default=0,
        metavar="N",
        help="seeded random multi-fault and timing combinations (default 0)",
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
        help="how long --pairs or --thorough makes a slow write or generation (default 1500)",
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
    sub.add_argument(
        "--random", type=int, default=0, metavar="N", help="seeded random combinations"
    )
    sub.add_argument(
        "--workers", type=int, metavar="N", help="worker processes for differential search"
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
        default=None,
        metavar="A,B",
        help='faults to inject during search (default: "none", or --fault-profile)',
    )
    sub.add_argument(
        "--fault-profile",
        choices=tuple(cases.FAULT_PROFILES),
        default=None,
        help="named fault set: backend, providers, lifecycle, or all",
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
    with patches.scope():
        return _main(argv)


def _main(argv: Sequence[str] | None) -> int:
    if argv is None and "LOGURU_LEVEL" not in os.environ:
        patches.setitem(os.environ, "LOGURU_LEVEL", "WARNING")
    args = _parser().parse_args(argv)
    try:
        if args.run in (_init, _run, _record, _search, _replay, _crosscheck, _diff):
            _scenario_path()
        return int(args.run(args))
    except KeyboardInterrupt:
        print("earful: interrupted", file=sys.stderr)
        return 130
    except SystemExit as exc:
        print(f"earful: scenario called sys.exit({exc.code!r})", file=sys.stderr)
        return REFUSED
    except (Refused, ImportError, OSError, ValueError) as exc:
        reason = " ".join(safe_str(exc).splitlines())
        print(f"earful: {reason}", file=sys.stderr)
        return REFUSED
    except Exception:  # noqa: BLE001 - final CLI barrier returns INTERNAL (4) instead of 1
        traceback.print_exc(file=sys.stderr)
        return INTERNAL
