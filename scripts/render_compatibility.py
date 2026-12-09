"""Generate the compatibility page from the release, capability, and CI data."""

from __future__ import annotations

import argparse
import ast
import importlib
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import ci_scope

ROOT = ci_scope.ROOT
PAGE = ROOT / "docs/compatibility.md"
TEMPLATE = ROOT / "scripts/compatibility.md.in"
CAPABILITIES = ROOT / "docs/capabilities.toml"
SYSTEM = {"linux": "Linux", "macos": "macOS"}
SOURCE = {"checkout": "the checkout", "wheel": "the built wheel"}
ISSUES = {"lk": ("3702", "5509", "6569"), "pc": ("5823",)}


def capabilities() -> dict[str, Any]:
    toml = importlib.import_module("tomllib" if sys.version_info >= (3, 11) else "tomli")
    with CAPABILITIES.open("rb") as source:
        return toml.load(source)


def assigned(path: Path, name: str) -> ast.expr:
    """Read a top-level assignment without importing its framework or dependencies."""
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            return node.value
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
            and node.value is not None
        ):
            return node.value
    raise ValueError(f"{path}: no assignment to {name}")


def table(headers: tuple[str, ...], rows: Sequence[tuple[str, ...]]) -> str:
    def line(cells: tuple[str, ...]) -> str:
        return "| " + " | ".join(cells).rstrip() + " |"

    return "\n".join(line(cells) for cells in [headers, ("---",) * len(headers), *rows])


def release_table(framework: str, package: str) -> str:
    issues = ISSUES[framework]
    fixed = [
        ast.literal_eval(assigned(ROOT / f"scripts/spike_{issue}.py", "FIXED_IN"))
        for issue in issues
    ]
    rows = []
    for release, as_of in ci_scope.SUPPORT[package].tested_dates.items():
        installed = tuple(map(int, release.split(".")))
        states = tuple(
            "repaired" if boundary is not None and installed >= boundary else "present"
            for boundary in fixed
        )
        rows.append((release, as_of, f"`compat/{framework}-{release}.lock.txt`", *states))
    return table((package, "Dependencies as of", "Lock file", *(f"#{i}" for i in issues)), rows)


def ci_tables() -> tuple[str, str]:
    cells = sorted(ci_scope.plan("full", None).cells)
    lk = []
    for release in ci_scope.LIVEKIT:
        runs = [c for c in cells if c.framework == "lk" and c.version == release]
        hosts = ", ".join(SYSTEM[c.system] for c in runs if c.python == "3.13")
        more = ", ".join(c.python for c in runs if c.python != "3.13")
        lk.append((release, hosts, more))
    pc = sorted((c.version, c.python, c.system, c.source) for c in cells if c.framework == "pc")
    return (
        table(("livekit-agents", "Python 3.13", "Other Pythons, on Linux"), lk),
        table(
            ("pipecat-ai", "Python", "System", "Earful installed from"),
            [(v, py, SYSTEM[host], SOURCE[source]) for v, py, host, source in pc],
        ),
    )


def clock_table_rows() -> str:
    declared = assigned(ROOT / "src/earful/scripted/clock.py", "VIRTUAL_READS")
    assert isinstance(declared, ast.Dict)
    groups = (
        ("time", "time_ns"),
        ("perf_counter",),
        ("perf_counter_ns",),
        ("monotonic", "monotonic_ns"),
    )
    names = {ast.literal_eval(key) for key in declared.keys if key is not None}
    assert names == {name for group in groups for name in group}
    details = (
        (
            "1 700 000 000 s plus the loop's time. A read at the same loop instant as the one "
            "before it is 1 µs later"
        ),
        "The loop's time, with the same 1 µs step",
        "The loop's time, 1 ns later on each read at one instant",
        "The loop's time",
    )
    rows = []
    for group, detail in zip(groups, details):
        reads = [f"`time.{name}()`" for name in group]
        if "monotonic" in group:
            reads.append("`loop.time()`")
        rows.append(f"| {', '.join(reads)} | {detail} |")
    return "\n".join(rows)


def capability_table(rows: list[dict[str, Any]]) -> str:
    def adapter(row: dict[str, Any], name: str) -> str:
        paths = dict.fromkeys(target.partition("::")[0] for target in row[f"{name}_proof"])
        proofs = [f"[{index}](../{path})" for index, path in enumerate(paths, 1)]
        detail = row[f"{name}_detail"]
        return f"**{row[f'{name}_status']}**. {detail} {' '.join(proofs)}"

    return table(
        ("Area", "Capability", "LiveKit", "Pipecat"),
        [
            (row["category"], row["feature"], adapter(row, "livekit"), adapter(row, "pipecat"))
            for row in rows
        ],
    )


def render() -> str:
    matrix = capabilities()
    lk = ci_scope.SUPPORT["livekit-agents"]
    pc = ci_scope.SUPPORT["pipecat-ai"]
    livekit_ci, pipecat_ci = ci_tables()
    options = matrix["option_tables"]
    lk_bundles = sorted(p.name for p in (ROOT / "tests/bundles").glob("lk-*") if p.is_dir())
    pc_bundles = sorted(p.name for p in (ROOT / "tests/bundles").glob("pc-*") if p.is_dir())
    lk_golden = sorted(
        {
            p.name.removeprefix(f"lk-{lk.tested[0]}.").split(".")[0]
            for p in (ROOT / "tests/golden").glob(f"lk-{lk.tested[0]}.*.jsonl")
        }
    )
    pc_golden = sorted(
        {
            p.name.removeprefix(f"pc-{pc.tested[0]}.").split(".")[0]
            for p in (ROOT / "tests/golden").glob(f"pc-{pc.tested[0]}.*.jsonl")
        }
    )
    return TEMPLATE.read_text().format(
        LIVEKIT_RELEASES=release_table("lk", "livekit-agents"),
        LIVEKIT_COUNT=len(lk.tested),
        LIVEKIT_DEFECT_COUNT=len(ISSUES["lk"]),
        LIVEKIT_BUNDLE_COUNT=len(lk_bundles),
        LIVEKIT_GOLDEN_COUNT=len(lk_golden),
        LIVEKIT_LOWEST=lk.lowest,
        LIVEKIT_BELOW=lk.below,
        LIVEKIT_SERIES=lk.tested[-1].rsplit(".", 1)[0],
        LIVEKIT_EXCLUDED=lk.excluded_from,
        PIPECAT_RELEASES=release_table("pc", "pipecat-ai"),
        PIPECAT_BUNDLE_COUNT=len(pc_bundles),
        PIPECAT_GOLDEN_COUNT=len(pc_golden),
        PIPECAT_SERIES=", ".join(dict.fromkeys(v.rsplit(".", 1)[0] for v in pc.tested)),
        PIPECAT_LOWEST=pc.lowest,
        PIPECAT_BELOW=pc.below,
        LIVEKIT_CI=livekit_ci,
        PIPECAT_CI=pipecat_ci,
        SESSION_OPTIONS=table(
            ("Option", "What Earful does", "In the header"),
            [(r["options"], r["detail"], r["header"]) for r in options["session"]],
        ),
        AGENT_OPTIONS=table(
            ("Option", "What Earful does"), [(r["options"], r["detail"]) for r in options["agent"]]
        ),
        CAPABILITIES=capability_table(matrix["capability"]),
        VIRTUAL_READS=clock_table_rows(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the page needs regeneration")
    args = parser.parse_args()
    rendered = render().encode("utf-8")
    if args.check:
        if PAGE.read_bytes() != rendered:
            print(
                f"{PAGE} needs regeneration. Run python3 scripts/render_compatibility.py.",
                file=sys.stderr,
            )
            return 1
    else:
        PAGE.write_bytes(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
