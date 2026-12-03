"""The newest supported adapters agree on the same reference conversations."""

from pathlib import Path

import pytest

from earful.core.checker import check
from earful.core.diff import compare_ledgers
from earful.core.ledger import read_jsonl
from earful.scripted.reference_cases import REFERENCES
from earful.scripted.releases import SUPPORT

GOLDEN = Path(__file__).parent / "golden"


@pytest.mark.parametrize("name", REFERENCES)
def test_shared_reference_verdict_effect_and_liveness_parity(name):
    lk = SUPPORT["livekit-agents"].tested[-1]
    pc = SUPPORT["pipecat-ai"].tested[-1]
    livekit = read_jsonl(GOLDEN / f"lk-{lk}.{name}.ledger.normalized.jsonl")
    pipecat = read_jsonl(GOLDEN / f"pc-{pc}.{name}.ledger.normalized.jsonl")
    livekit_report, pipecat_report = check(livekit), check(pipecat)
    assert livekit_report.valid and pipecat_report.valid
    assert livekit_report.outcomes() == pipecat_report.outcomes()
    assert compare_ledgers(livekit, pipecat, aspects=("effects", "verdicts", "liveness")) == []
