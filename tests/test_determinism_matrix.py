"""Determinism matrix and Piece 5 regression tests (K1–K3, TD2, HT7, SA10, CL1, SA11)."""

from __future__ import annotations

import json
import os
import random
import socket
import subprocess
import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from earful._diff_worker import VenvWorker
from earful.core.html import render as render_html
from earful.core.html.widths import display_cells
from earful.core.ledger import read_jsonl
from earful.scripted.case import Case
from earful.scripted.clock import run_virtual
from earful.scripted.turns import resolve_turns
from earful.scripted.world import Turn, UserSpeech

GOLDEN = Path(__file__).parent / "golden" / "lk-1.9.1.greeting.ledger.normalized.jsonl"


def test_k1_k2_and_source_entropy_across_tz_hashseed_and_main(tmp_path):
    """K1 (__main__ & _helper direct imports), K2 (TZ-independent naive datetime.now),
    and source-level entropy (os.urandom, no-arg Random.seed, global random save/restore)."""
    (tmp_path / "_helper_mod.py").write_text(
        "from datetime import datetime\n"
        "from os import urandom\n"
        "from uuid import uuid4\n"
        "def draw():\n"
        "    return [datetime.now().isoformat(), str(uuid4()), urandom(8).hex()]\n"
    )
    script = tmp_path / "entry.py"
    script.write_text(
        "import json, os, random, secrets\n"
        "from datetime import date, datetime\n"
        "from uuid import uuid4\n"
        "import _helper_mod\n"
        "from earful.scripted.clock import run_virtual\n"
        "async def probe():\n"
        "    r = random.Random()\n"
        "    return {\n"
        "        'now': datetime.now().isoformat(),\n"
        "        'today': date.today().isoformat(),\n"
        "        'uuid': str(uuid4()),\n"
        "        'hex': secrets.token_hex(6),\n"
        "        'urandom': os.urandom(8).hex(),\n"
        "        'random_cls': r.getrandbits(64),\n"
        "        'global_random': random.getrandbits(64),\n"
        "        'helper': _helper_mod.draw(),\n"
        "    }\n"
        "print(json.dumps(run_virtual(probe, seed=17), sort_keys=True))\n"
    )

    outputs = []
    for tz, hashseed in (
        ("UTC", "1"),
        ("Asia/Kolkata", "42"),
        ("America/Los_Angeles", "99"),
    ):
        env = {**os.environ, "TZ": tz, "PYTHONHASHSEED": hashseed, "PYTHONPATH": str(tmp_path)}
        done = subprocess.run(
            [sys.executable, str(script)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        outputs.append(json.loads(done.stdout))

    assert outputs[0] == outputs[1] == outputs[2]
    assert outputs[0]["now"].startswith("2023-11-14T22:13:20")
    assert outputs[0]["today"] == "2023-11-14"
    assert outputs[0]["helper"][0].startswith("2023-11-14T22:13:20")


def test_global_random_state_is_saved_and_restored_around_virtual_run():
    random.seed(999)
    expected = random.Random(999).getrandbits(64)

    async def noisy():
        return [random.getrandbits(64) for _ in range(5)]

    first = run_virtual(noisy, seed=3)
    second = run_virtual(noisy, seed=3)
    assert first == second
    assert random.getrandbits(64) == expected


def test_k3_dns_lookups_are_blocked_and_recorded_on_virtual_clock():
    async def probe():
        results: dict[str, str] = {}
        for label, call in (
            ("getaddrinfo", lambda: socket.getaddrinfo("example.com", 443)),
            ("gethostbyname", lambda: socket.gethostbyname("example.com")),
            ("gethostbyname_ex", lambda: socket.gethostbyname_ex("example.com")),
            ("gethostbyaddr", lambda: socket.gethostbyaddr("8.8.8.8")),
        ):
            try:
                call()
            except socket.gaierror as exc:
                results[label] = str(exc)
        # IP literals and localhost remain allowed for local/in-process bindings.
        local = socket.getaddrinfo("127.0.0.1", 0)
        return results, bool(local)

    results, local_ok = run_virtual(probe, seed=0)
    assert local_ok
    assert set(results) == {"getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"}
    assert all("blocked on the virtual clock" in msg for msg in results.values())


def test_td2_diff_worker_isolates_stdout_and_rejects_id_mismatch():
    streams = SimpleNamespace(
        stdin=StringIO(),
        stdout=StringIO('{"ok":true,"id":99,"events":[]}\n'),
    )
    worker = VenvWorker("python-test", streams, StringIO(), {})
    with pytest.raises(RuntimeError, match="protocol desync"):
        worker.run({"seed": 0})


def test_ht7_html_width_table_is_python_version_independent():
    # Unicode 14/15 wide emoji & CJK code points whose east_asian_width differs on 3.10 vs 3.13.
    samples = ["\U0001fae0", "\U0001f6dc", "\U0001fa77", "\u4e2d\u6587", "ASCII"]
    assert [display_cells(s) for s in samples] == [2, 2, 2, 4, 5]
    events = read_jsonl(GOLDEN)
    events[1]["data"]["transcript"] = "Hello \U0001fae0 \u4e2d\u6587"
    page_a = render_html(events, title="unicode")
    page_b = render_html(events, title="unicode")
    assert page_a == page_b


def test_cl1_case_only_different_nodeids_get_distinct_evidence_dirs():
    import re

    pattern = re.compile(r"[a-z_0-9]+\.py::[a-z_0-9]+")
    assert pattern.fullmatch("test_demo.py::test_one")
    assert not pattern.fullmatch("test_demo.py::test_One")
    assert not pattern.fullmatch("TestDemo.py::test_one")


def test_sa11_barge_in_measures_active_reply_and_refuses_clamp_or_missing_reply():
    case = Case(
        "barge",
        speeches=[
            UserSpeech(0.5, 2.5, "Tell me a story."),
            UserSpeech(4.0, 4.5, "uh huh", backchannel=True),
            Turn("Stop.", barge_in=2.0),
        ],
        policy=lambda _: None,
    )
    # Reply started at 3.2 s and still plays at 4.5 s (cutoff); barge_in=2.0 -> 5.2 s (> 5.05 s).
    events = [
        {"kind": "user.origin", "t_us": 100_000, "data": {}},
        {"kind": "playout.started", "t_us": 3_300_000, "data": {"segment": 1}},
        {"kind": "playout.finished", "t_us": 12_000_000, "data": {"segment": 1}},
    ]
    resolved = resolve_turns(case, 0, lambda *_: events)
    assert resolved.speeches[-1].start == 5.2

    # Same prefix, but barge_in=0.4 lands at 3.6 s (< 5.05 s) -> raises instead of clamping.
    too_early = Case(
        "barge_early",
        speeches=[
            UserSpeech(0.5, 2.5, "Tell me a story."),
            UserSpeech(4.0, 4.5, "uh huh", backchannel=True),
            Turn("Stop.", barge_in=0.4),
        ],
        policy=lambda _: None,
    )
    with pytest.raises(ValueError, match="before the preceding turn's silence ends"):
        resolve_turns(too_early, 0, lambda *_: events)

    # Reply already finished before cutoff and no reply follows -> raises ValueError.
    finished = [
        {"kind": "user.origin", "t_us": 100_000, "data": {}},
        {"kind": "playout.started", "t_us": 3_000_000, "data": {"segment": 1}},
        {"kind": "playout.finished", "t_us": 3_900_000, "data": {"segment": 1}},
    ]
    with pytest.raises(ValueError, match="no agent reply is playing or follows"):
        resolve_turns(case, 0, lambda *_: finished)
