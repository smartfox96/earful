"""Reproduce pipecat-ai/pipecat#5823 and check the conversation without the cough.

python scripts/spike_5823.py [OUT_DIR]
"""

import json
import sys
from pathlib import Path

from earful.core.checker import FAIL, PASS
from earful.core.ledger import write_jsonl
from earful.pipecat import run
from earful.pipecat.cases import cough_during_tool_call
from earful.pipecat.scenario import environment

FIXED_IN: tuple[int, int, int] | None = None


def main(out: Path | None = None) -> int:
    runs = [run(cough_during_tool_call) for _ in range(20)]
    result = runs[0]
    report = result.report
    control = cough_during_tool_call()
    control.speeches = control.speeches[:1]
    clean = run(control)

    versions = environment()
    installed = versions["pipecat-ai"]
    version = tuple(map(int, installed.split(".")[:3]))
    expected = PASS if FIXED_IN is not None and version >= FIXED_IN else FAIL
    failures = [f.rule for verdict in report.results["L1"].failures for f in verdict.findings]
    a2 = report.results["A2"]
    committed = a2.verdicts[0].measures["committed"]
    distinct = len({item.hash for item in runs})
    summary = {
        "versions": versions,
        "outcomes": report.outcomes(),
        "durable_reservations_for_one_intent": committed,
        "liveness_failures": failures,
        "control_outcomes": clean.report.outcomes(),
        "repeat_runs": len(runs),
        "distinct_hashes": distinct,
    }
    print(json.dumps(summary, indent=2))
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        tag = f"pc-{installed}.cough_during_tool_call"
        (out / f"{tag}.summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        (out / f"{tag}.report.json").write_text(json.dumps(report.to_json(), indent=2) + "\n")
        write_jsonl(result.events, out / f"{tag}.ledger.normalized.jsonl", normalized=True)

    wrong = []
    liveness = report.outcome("L1")
    if liveness != expected:
        wrong.append(f"L1 is {liveness} on pipecat-ai {installed}, where it should be {expected}")
    if expected == FAIL and failures != ["milestone 3"]:
        wrong.append(f"L1 broke {failures!r}, expected only milestone 3")
    if a2.outcome != PASS or committed != 1:
        wrong.append(f"A2 is {a2.outcome} with {committed} committed reservations")
    if clean.report.failures or clean.report.outcome("L1") != PASS:
        wrong.append("the control without the cough did not answer")
    if distinct != 1:
        wrong.append(f"{len(runs)} runs gave {distinct} different ledgers")
    if wrong:
        print("#5823: " + "; ".join(wrong), file=sys.stderr)
    return int(bool(wrong))


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else None))
