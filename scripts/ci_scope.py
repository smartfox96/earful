"""What a run of ci has to do: the jobs a change selects, and the reason for each.

  python3 scripts/ci_scope.py --explain <base> [<head>]   the jobs a diff selects, and why
  python3 scripts/ci_scope.py --table                      the table, as CONTRIBUTING.md shows it
  python3 scripts/ci_scope.py --github                     for a run of ci at HEAD, from the
      variables the workflow sets: TIER, EVENT, ACTION, BEFORE and BASE_SHA

A path selects what the first rule it matches says. A path no rule matches selects the
group "broad". The full tier runs everything whatever changed, and the release tier the
same with fewer macOS cells. Needs Python 3.10 and git.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import mutate

# Each supported release, oldest first, with the date its environment is resolved as of.
SUPPORT = runpy.run_path(str(ROOT / "src/earful/scripted/releases.py"))["SUPPORT"]
LIVEKIT: dict[str, str] = SUPPORT["livekit-agents"].tested_dates
PIPECAT: dict[str, str] = SUPPORT["pipecat-ai"].tested_dates
# Every other Python the package supports runs once, with one LiveKit release.
NEWEST_LIVEKIT = next(reversed(LIVEKIT))
OTHER_PYTHONS = {
    "3.10": "1.6.6",
    "3.11": next(iter(LIVEKIT)),
    "3.12": NEWEST_LIVEKIT,
    "3.14": NEWEST_LIVEKIT,
}

# What a group of paths runs before a pull request merges. An item is a job, a cell
# ("lk <releases> <system>", "pc <releases> <system> <python> [wheel]"), or another group.
# <releases> is every, oldest or newest, and for a lock file its: the release it names.
GROUPS = {
    "prose": ("prose",),
    "pipecat": ("lint", "pc every linux 3.13"),
    "livekit": ("lint", "lk oldest linux", "lk newest linux", "quickstart"),
    "its release": ("lk its linux",),
    "core": ("livekit", "pc newest linux 3.13", "wheel"),
    "checker": ("core", "bare"),
    "report": ("lint", "lk newest linux", "report"),
    "build": (
        "lint",
        "lk oldest linux",
        "lk newest linux",
        "pc newest linux 3.12 wheel",
        "wheel",
        "quickstart",
    ),
    "breaks": ("lint",),
    "broad": ("core", "report", "bare"),
}
# What the full tier runs: each night on main and on request.
FULL = (
    "prose",
    "lint",
    "wheel",
    "quickstart",
    "report",
    "bare",
    "lk every linux",
    "lk every macos",
    "lk other pythons",
    "pc every linux 3.13",
    "pc every linux 3.11",
    "pc every linux 3.12 wheel",
    "pc every macos 3.13",
)
# What a release runs on its commit: the full tier with macOS on the edge releases alone.
# GitHub runs few macOS jobs at a time, and one it never starts fails the release.
MACOS_IN_A_RELEASE = ("lk oldest macos", "lk newest macos", "pc newest macos 3.13")
RELEASE = tuple(item for item in FULL if "macos" not in item.split()) + MACOS_IN_A_RELEASE
TIERS = {"full": FULL, "release": RELEASE}

# The first rule a path matches decides. "*" stays within a directory and "**" does not.
# "declared" is the framework the file needs: a test file's pytest.importorskip, a helper's
# imports. Anything no rule names is broad, the workflows and scripts among them.
RULES = (
    ("docs/**", "prose"),
    ("*.md", "prose"),
    (".github/ISSUE_TEMPLATE/**", "prose"),
    (".github/pull_request_template.md", "prose"),
    ("compat/lk-*.lock.txt", "its release"),
    ("compat/pc-*.lock.txt", "pipecat"),
    ("src/earful/pipecat/**", "pipecat"),
    ("examples/conftest.py", "core"),
    ("examples/pipecat_booking/**", "pipecat"),
    ("examples/pipecat_qa/**", "pipecat"),
    ("tests/golden/pc-*", "pipecat"),
    ("tests/shapes/pipecat/**", "pipecat"),
    ("src/earful/livekit/**", "livekit"),
    ("examples/booking/**", "livekit"),
    ("examples/qa/**", "livekit"),
    ("examples/worker/**", "livekit"),
    ("skills/**", "livekit"),
    ("tests/golden/lk-*", "livekit"),
    ("tests/bundles/pc-**", "pipecat"),
    ("tests/bundles/lk-**", "livekit"),
    ("tests/shapes/livekit/**", "livekit"),
    ("src/earful/core/html/**", "report"),
    ("src/earful/core/checker/**", "checker"),
    ("src/earful/core/outcome.py", "checker"),
    ("tests/test_pre_101_core.py", "checker"),
    ("tests/test_single_slips_core.py", "checker"),
    ("tests/test_fault_targeting_and_al.py", "checker"),
    ("tests/test_rule_agreement.py", "checker"),
    ("tests/test_checker.py", "checker"),
    ("tests/test_temporal_and_policies.py", "checker"),
    ("tests/test_hardening_core.py", "checker"),
    ("tests/test_ledger_v2.py", "checker"),
    ("tests/test_cli.py", "checker"),
    ("tests/mutants.py", "breaks"),
    ("tests/mutants_seconds.json", "breaks"),
    ("tests/conftest.py", "core"),
    ("tests/*.py", "declared"),
    ("tests/shapes/*.py", "declared"),
    ("tests/twice/*.py", "declared"),
    ("tests/http_rows/**", "core"),
    ("src/earful/releases.toml", "broad"),
    ("src/**", "core"),
    ("pyproject.toml", "build"),
    ("LICENSE", "build"),
    ("NOTICE", "build"),
    (".gitignore", "build"),
)
UNKNOWN = "broad"
# On a pull request a middle LiveKit release leaves out the slow tests: the oldest and
# the newest run them, and every cell runs them in the full tier.
SLOW_ON_A_CHANGE = ("oldest", "newest")

_SYSTEMS = {"linux": "ubuntu-latest", "macos": "macos-latest"}
_NAMES = {"linux": "Linux", "macos": "macOS"}
_JOBS = {
    "prose": "the tests that read the pages",
    "lint": "format, lint, types",
    "wheel": "the wheel installs clean",
    "quickstart": "the quickstart from the wheel",
    "report": "the example reports",
    "bare": "no framework, the oldest jsonschema",
}
# The jobs of checks.yml after the scope, in its order.
JOB_ORDER: tuple[str, ...] = ("prose", "lint", "wheel", "quickstart", "report", "livekit")
JOB_ORDER += ("pipecat", "bare", "control", "breaks")
_SKIPS_ITSELF = re.compile(r'^pytest\.importorskip\("(livekit|pipecat)[."]', re.MULTILINE)
_IMPORTS = re.compile(r"^\s*(?:import|from)\s+(?:earful\.)?(livekit|pipecat)\b", re.MULTILINE)


@dataclass(frozen=True, order=True)
class Cell:
    framework: str  # lk or pc
    version: str
    system: str  # linux or macos
    python: str
    source: str = "checkout"  # or wheel

    @property
    def name(self) -> str:
        built = " / the wheel" if self.source == "wheel" else ""
        return f"{self.framework} {self.version} / {_NAMES[self.system]} / py{self.python}{built}"


@dataclass
class Plan:
    tier: str
    jobs: dict[str, str] = field(default_factory=dict)  # a job, and why it runs
    cells: dict[Cell, str] = field(default_factory=dict)
    breaks: list[mutate.Mutant] = field(default_factory=list)
    breaks_why: str = ""
    paths: list[tuple[str, str, str]] = field(default_factory=list)  # path, rule, group
    since: str = ""  # the commit the breaks are chosen since; empty for every break

    @property
    def left(self) -> list[str]:
        """What the full tier runs and this run does not."""
        jobs, cells = _expand(FULL, "")
        left = [_JOBS[j] for j in jobs if j not in self.jobs and j != "prose"]
        left += [cell.name for cell in sorted(cells) if cell not in self.cells]
        if len(self.breaks) < len(mutate.MUTANTS):
            left.append(f"{len(mutate.MUTANTS) - len(self.breaks)} deliberate breaks")
        return left


def _pattern(glob: str) -> re.Pattern[str]:
    parts = re.split(r"(\*\*|\*)", glob)
    swap = {"**": ".*", "*": "[^/]*"}
    return re.compile("".join(swap.get(part, re.escape(part)) for part in parts))


def rule_of(path: str) -> tuple[str, str]:
    """The rule ``path`` matches, as its pattern and its group."""
    for glob, group in RULES:
        if _pattern(glob).fullmatch(path):
            return glob, group
    return "no rule", UNKNOWN


def declared(text: str, test_file: bool) -> str:
    """The group of a file under tests/: the framework it says it needs, or core."""
    found = set((_SKIPS_ITSELF if test_file else _IMPORTS).findall(text))
    if len(found) == 1:
        return {"livekit": "livekit", "pipecat": "pipecat"}[found.pop()]
    return "core" if not found else UNKNOWN


def group_of(path: str, read: Callable[[str], str | None]) -> tuple[str, str]:
    """The rule ``path`` matches and the group it selects. ``read`` gives a file's text."""
    glob, group = rule_of(path)
    if group == "declared":
        text = read(path)
        group = UNKNOWN if text is None else declared(text, Path(path).name.startswith("test_"))
    return glob, group


def _cells(item: str, release: str | None) -> list[Cell]:
    words = item.split()
    if words[1:] == ["other", "pythons"]:
        return [Cell("lk", v, "linux", py) for py, v in OTHER_PYTHONS.items()]
    framework, which, system = words[:3]
    python = words[3] if len(words) > 3 else "3.13"
    source = words[4] if len(words) > 4 else "checkout"
    versions = list(LIVEKIT if framework == "lk" else PIPECAT)
    chosen = {
        "every": versions,
        "oldest": versions[:1],
        "newest": versions[-1:],
        "its": [release] if release in LIVEKIT else versions,
    }[which]
    return [Cell(framework, v, system, python, source) for v in chosen]


def _expand(items: tuple[str, ...], path: str) -> tuple[list[str], list[Cell]]:
    """The jobs and the cells ``items`` stand for. ``path`` names the release of a lock file."""
    jobs: list[str] = []
    cells: list[Cell] = []
    for item in items:
        more_cells: list[Cell] = []
        if item in _JOBS:
            more_jobs = [item]
        elif item in GROUPS:
            more_jobs, more_cells = _expand(GROUPS[item], path)
        else:
            found = re.fullmatch(r"compat/lk-(.+)\.lock\.txt", path)
            more_jobs, more_cells = [], _cells(item, found.group(1) if found else None)
        jobs += [j for j in more_jobs if j not in jobs]
        cells += [c for c in more_cells if c not in cells]
    return jobs, cells


def plan(tier: str, paths: list[str] | None, read=None, before=None) -> Plan:
    """What a run does. ``paths`` None: everything, as when the base cannot be read."""
    result = Plan(tier)
    if tier in TIERS or paths is None:
        why = f"the {tier} tier" if tier in TIERS else "the change cannot be read"
        jobs, cells = _expand(TIERS.get(tier, FULL), "")
        result.jobs = dict.fromkeys(jobs, why)
        result.cells = dict.fromkeys(cells, why)
        result.breaks, result.breaks_why = list(mutate.MUTANTS), why
        return _without_extra_prose(result)
    read = read or (lambda path: None)
    for path in paths:
        glob, group = group_of(path, read)
        result.paths.append((path, glob, group))
        jobs, cells = _expand(GROUPS[group], path)
        why = f"{path} is {group}" if glob != "no rule" else f"no rule names {path}"
        for job in jobs:
            result.jobs.setdefault(job, why)
        for cell in cells:
            result.cells.setdefault(cell, why)
    result.breaks = mutate.chosen(paths, before)
    result.breaks_why = "those the changed files can affect (scripts/mutate.py)"
    return _without_extra_prose(result)


def _without_extra_prose(result: Plan) -> Plan:
    """The slow page tests run only in Linux Python 3.13 LiveKit cells whose slow steps
    are enabled, alongside a Pipecat cell; drop the standalone prose job only then."""
    has_slow_lk = any(
        cell.framework == "lk"
        and cell.system == "linux"
        and cell.python == "3.13"
        and _slow(cell, result.tier)
        for cell in result.cells
    )
    has_pc = any(cell.framework == "pc" for cell in result.cells)
    if "prose" in result.jobs and has_slow_lk and has_pc:
        del result.jobs["prose"]
    return result


def _slow(cell: Cell, tier: str) -> bool:
    if tier in TIERS or cell.framework != "lk" or cell.system != "linux" or cell.python != "3.13":
        return True
    versions = list(LIVEKIT)
    edges = {"oldest": versions[0], "newest": versions[-1]}
    return cell.version in (edges[which] for which in SLOW_ON_A_CHANGE)


def github(result: Plan) -> dict[str, str]:
    """The outputs of the scope job: what each job of checks.yml reads."""
    newest = list(LIVEKIT)[-1]
    livekit = [
        {
            "name": cell.name,
            "version": cell.version,
            "as_of": LIVEKIT[cell.version],
            "os": _SYSTEMS[cell.system],
            "python": cell.python,
            "slow": _slow(cell, result.tier),
            "walkthrough": cell.system == "linux" and cell.python == "3.13",
            "control": cell == Cell("lk", newest, "linux", "3.13"),
        }
        for cell in sorted(result.cells)
        if cell.framework == "lk"
    ]
    pipecat = [
        {
            "name": cell.name,
            "version": cell.version,
            "as_of": PIPECAT[cell.version],
            "os": _SYSTEMS[cell.system],
            "python": cell.python,
            "from": cell.source,
        }
        for cell in sorted(result.cells)
        if cell.framework == "pc"
    ]
    n = mutate.part_count(result.breaks)
    parts = [{"part": k, "of": n} for k in range(1, n + 1)]
    ran = {
        *result.jobs,
        *(name for name, cells in (("livekit", livekit), ("pipecat", pipecat)) if cells),
    }
    ran |= {"control", "breaks"} if parts else set()
    due = [job for job in JOB_ORDER if job in ran]
    outputs = {job: str(job in result.jobs).lower() for job in _JOBS}
    outputs |= {
        "livekit": json.dumps(livekit),
        "pipecat": json.dumps(pipecat),
        "breaks": json.dumps(parts),
        "since": result.since,
        "due": json.dumps(due),
        "explained": json.dumps(explain(result)),
    }
    return outputs


def explain(result: Plan) -> str:
    lines = [f"Tier: {result.tier}."]
    if result.paths:
        lines.append(f"{len(result.paths)} changed paths:")
        width = max(len(path) for path, _, _ in result.paths)
        lines += [f"  {path:{width}}  {group}  ({glob})" for path, glob, group in result.paths]
    if not result.jobs and not result.cells and not result.breaks:
        lines.append("Nothing to run.")
    rows = [(_JOBS[job], why) for job, why in result.jobs.items()]
    rows += [(cell.name, why) for cell, why in sorted(result.cells.items())]
    if result.breaks:
        n = mutate.part_count(result.breaks)
        parts = "1 part" if n == 1 else f"{n} parts"
        rows.append((f"{len(result.breaks)} deliberate breaks, in {parts}", result.breaks_why))
    if rows:
        lines.append("Runs:")
        width = max(len(what) for what, _ in rows)
        lines += [f"  {what:{width}}  {why}" for what, why in rows]
    if result.left and result.tier != "full":
        lines.append("Left to the full tier:")
        lines += [f"  {what}" for what in result.left]
    return "\n".join(lines) + "\n"


def table() -> str:
    """The rules, and what each group selects, as two Markdown tables."""

    def describe(group: str) -> str:
        jobs, cells = _expand(GROUPS[group], "compat/lk-<release>.lock.txt")
        said = [_JOBS[job] for job in jobs]

        def releases(framework: str, source: str = "checkout") -> str:
            found = {c.version for c in cells if (c.framework, c.source) == (framework, source)}
            named = [v for v in {**LIVEKIT, **PIPECAT} if v in found]
            return " and ".join(filter(None, [", ".join(named[:-1]), *named[-1:]]))

        if group == "its release":
            said.append("LiveKit, that release alone")
        elif releases("lk"):
            said.append("LiveKit " + releases("lk"))
        if releases("pc"):
            said.append("Pipecat " + releases("pc"))
        if releases("pc", "wheel"):
            said.append("Pipecat " + releases("pc", "wheel") + " from the wheel")
        return "; ".join(said)

    rows = ["| Path | Group |", "| --- | --- |"]
    rows += [f"| `{glob}` | {group} |" for glob, group in RULES]
    rows += [f"| anything else | {UNKNOWN} |", "", "| Group | Runs before a pull request merges |"]
    rows.append("| --- | --- |")
    rows.append(
        "| declared | the group of the framework the file needs: livekit, pipecat or core |"
    )
    rows += [f"| {group} | {describe(group)} |" for group in GROUPS]
    return "\n".join(rows) + "\n"


def _git(*args: str) -> str:
    """Run git in the repository here: the workflow and a reader run this at its root."""
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def _known(commit: str) -> bool:
    try:
        _git("cat-file", "-e", f"{commit}^{{commit}}")
    except RuntimeError:
        return False
    return bool(commit)


def _reader(base: str, head: str):
    def read(path: str) -> str | None:
        for commit in (head, base):
            try:
                return _git("show", f"{commit}:{path}")
            except RuntimeError:
                continue
        return None

    return read


def from_diff(tier: str, base: str, head: str) -> Plan:
    if not _known(base):
        return plan(tier, None)
    raw = _git(
        "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", "-z", base, head
    )
    paths = [p for p in raw.split("\0") if p]
    before = mutate.breaks_at(base, Path.cwd()) if mutate.MUTANTS_FILE in paths else None
    result = plan(tier, paths, _reader(base, head), before)
    result.since = (
        "" if len(result.breaks) == len(mutate.MUTANTS) else _git("rev-parse", base).strip()
    )
    return result


def from_event(env: dict[str, str]) -> Plan:
    """The plan for a run of ci at HEAD, from what the workflow passes."""
    tier = env.get("TIER", "")
    if tier not in ("pull-request", *TIERS):
        raise SystemExit(f"TIER is {tier!r}; it can be pull-request, full or release")
    event = env.get("EVENT", "")
    if tier in TIERS:
        return plan(tier, None)
    if event == "pull_request":
        # HEAD is the merge of the pull request into its base, made by GitHub for this event.
        if env.get("ACTION") == "edited" and _git("rev-parse", "HEAD^1").strip() != env.get(
            "BASE_SHA"
        ):
            raise SystemExit(
                "The base of the pull request changed and GitHub has not merged it with the new "
                "base yet. Push to the branch again, or close and reopen the pull request."
            )
        return from_diff(tier, "HEAD^1", "HEAD")
    if event == "push":
        tested = subprocess.run(
            [str(ROOT / "scripts" / "ci_tested.sh"), _git("rev-parse", "HEAD").strip()],
            capture_output=True,
            text=True,
            check=False,
        )
        if tested.stdout.strip() == "tested=true":
            print("These files passed ci as a pull request: nothing to run again.", file=sys.stderr)
            return Plan(tier)
        return from_diff(tier, env.get("BEFORE", ""), "HEAD")
    raise SystemExit(f"EVENT is {event!r}; a pull-request tier runs for pull_request or push")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--explain", nargs="+", metavar="COMMIT", help="<base> [<head>]")
    how.add_argument("--table", action="store_true")
    how.add_argument("--github", action="store_true")
    args = parser.parse_args(argv)
    if args.table:
        print(table(), end="")
        return 0
    if args.explain:
        if len(args.explain) > 2:
            parser.error("--explain takes a base and, if it is not HEAD, a head")
        base, head = (*args.explain, "HEAD")[:2]
        print(explain(from_diff("pull-request", base, head)), end="")
        return 0
    result = from_event(dict(os.environ))
    for name, value in github(result).items():
        print(f"{name}={value}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as out:
            out.write(f"```\n{explain(result)}```\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
