"""Reproduce the interrupted realtime tool result from livekit/agents#6569.

python scripts/spike_6569.py [OUT_DIR]
"""

import json
import sys
from pathlib import Path

from earful.core.checker import FAIL, PASS
from earful.core.ledger import write_jsonl
from earful.livekit import run
from earful.livekit.cases import realtime_book_then_interrupt
from earful.livekit.scenario import environment

FIXED_IN = (1, 8, 12)
LOST_RESULT = "holds 1 call item(s) and 0 result item(s)"


def main(out: Path | None = None) -> int:
    versions = environment()
    version = tuple(map(int, versions["livekit-agents"].split(".")[:3]))
    runs = [run(realtime_book_then_interrupt) for _ in range(20)]
    result = runs[0]
    report = result.report
    control = realtime_book_then_interrupt()
    control.speeches = control.speeches[:1]
    clean = run(control)
    distinct = len({one.hash for one in runs})
    commits = sum(event["kind"] == "effect.committed" for event in result.events)
    truncations = sum(event["kind"] == "realtime.truncated" for event in result.events)
    findings = [f for verdict in report.results["M2"].failures for f in verdict.findings]
    affected = version < FIXED_IN
    expected = FAIL if affected else PASS
    summary = {
        "versions": versions,
        "outcomes": report.outcomes(),
        "memory_findings": [f.detail for f in findings],
        "durable_reservations_for_one_intent": commits,
        "realtime_truncations": truncations,
        "control_outcomes": clean.report.outcomes(),
        "repeat_runs": len(runs),
        "distinct_hashes": distinct,
    }
    print(json.dumps(summary, indent=2))
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        tag = f"lk-{versions['livekit-agents']}.realtime_book_then_interrupt"
        (out / f"{tag}.summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        (out / f"{tag}.report.json").write_text(json.dumps(report.to_json(), indent=2) + "\n")
        write_jsonl(result.events, out / f"{tag}.ledger.normalized.jsonl", normalized=True)

    wrong = []
    for contract in ("A2", "M2"):
        if report.outcome(contract) != expected:
            wrong.append(f"{contract} is {report.outcome(contract)} where it should be {expected}")
    if affected and (
        "A2/rule" not in report.broken()
        or not findings
        or any(f.rule != "rule d" or LOST_RESULT not in f.detail for f in findings)
    ):
        wrong.append("the interrupted run did not show a retained call and its lost result")
    if commits != (2 if affected else 1) or truncations != 1:
        wrong.append(f"the interrupted run had {commits} commits and {truncations} truncations")
    if (
        clean.report.failures
        or any(clean.report.outcome(c) != PASS for c in ("A2", "A3", "M2", "L1"))
        or sum(event["kind"] == "effect.committed" for event in clean.events) != 1
    ):
        wrong.append("the uninterrupted control did not finish one booking and answer")
    if distinct != 1:
        wrong.append(f"{len(runs)} runs gave {distinct} different ledgers")
    if wrong:
        print("#6569: " + "; ".join(wrong), file=sys.stderr)
    return int(bool(wrong))


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else None))
