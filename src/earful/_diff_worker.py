"""Persistent JSON-lines subprocess worker for cross-environment ``earful diff``."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import IO, Any

from .core import case as cases
from .core.diff import DiffResult, diff_runs
from .core.search import DEFAULT_VARIABLES, OFFSETS_US, WAIT_US, CaseRefused


def _serve(reference: str, seed: int) -> None:
    """Worker loop: read case JSON lines on stdin, write ledger JSON lines on stdout."""
    protocol_out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr):
        logging.getLogger("livekit").propagate = False
        here = os.getcwd()
        if here not in sys.path:
            sys.path.insert(0, here)
        from . import _adapters

        _adapter, source = _adapters.select(reference)
        default_case = source.default(seed)
        cache: dict[str, list[dict[str, Any]]] = {}
        try:
            fw_events = source.run(default_case)
            cache[cases.canonical(default_case)] = fw_events
            framework = fw_events[0]["data"]["framework"] if fw_events else {}
        except Exception:  # noqa: BLE001
            framework = {}

    def send(payload: dict[str, Any]) -> None:
        protocol_out.write(json.dumps(payload, separators=(",", ":")) + "\n")
        protocol_out.flush()

    send({"ok": True, "default": default_case, "framework": framework})
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        if req.get("cmd") == "quit":
            break
        case_data = req["case"]
        key = cases.canonical(case_data)
        if key in cache:
            send({"ok": True, "events": cache[key]})
            continue
        try:
            with contextlib.redirect_stdout(sys.stderr):
                events = source.run(case_data)
            cache[key] = events
            send({"ok": True, "events": events})
        except CaseRefused as exc:
            send({"ok": False, "refused": str(exc)})
        except Exception as exc:  # noqa: BLE001
            send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


class VenvWorker:
    """Runs cases sequentially inside a target Python interpreter with one-time import cost."""

    def __init__(
        self,
        python: str | Path,
        proc: subprocess.Popen[str],
        err_file: IO[str],
        default_case: cases.Case,
        framework: dict[str, Any],
    ) -> None:
        self.python = str(python)
        self._proc = proc
        self._err_file = err_file
        self.default_case = default_case
        self.framework = framework

    @property
    def label(self) -> str:
        name = self.framework.get("name")
        ver = self.framework.get("version")
        return f"{name} {ver}" if name and ver else self.python

    def _read_err(self) -> str:
        self._err_file.flush()
        self._err_file.seek(0)
        return self._err_file.read().strip()

    def run(self, case: cases.Case) -> list[dict[str, Any]]:
        proc = self._proc
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps({"case": case}, separators=(",", ":")) + "\n")
        proc.stdin.flush()
        reply = proc.stdout.readline()
        if not reply:
            raise RuntimeError(f"worker {self.python} exited mid-run: {self._read_err()}")
        msg = json.loads(reply)
        if msg.get("ok"):
            return list(msg["events"])
        if "refused" in msg:
            raise CaseRefused(msg["refused"])
        raise RuntimeError(msg.get("error", "worker error"))


@contextlib.contextmanager
def open_worker(python: str | Path, scenario: str, *, seed: int = 0) -> Iterator[VenvWorker]:
    """Start a persistent diff worker subprocess and shut it down cleanly on exit."""
    env = {**os.environ, "LOGURU_LEVEL": "WARNING"}
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as err_file:
        proc = subprocess.Popen(
            [str(python), "-B", "-m", "earful._diff_worker", scenario, str(seed)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err_file,
            text=True,
            env=env,
        )
        try:
            assert proc.stdout is not None
            hello = proc.stdout.readline()
            if not hello:
                err_file.flush()
                err_file.seek(0)
                raise RuntimeError(
                    f"worker {python} exited before startup: {err_file.read().strip()}"
                )
            msg = json.loads(hello)
            if not msg.get("ok"):
                raise RuntimeError(f"worker {python} failed startup: {msg}")
            yield VenvWorker(python, proc, err_file, msg["default"], msg.get("framework") or {})
        finally:
            with contextlib.suppress(OSError, ValueError):
                if proc.stdin:
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def diff_environments(
    scenario: str,
    env_a: str | Path,
    env_b: str | Path,
    *,
    case: cases.Case | None = None,
    seed: int = 0,
    aspects: Sequence[str] = ("effects",),
    variables: Iterable[str] = DEFAULT_VARIABLES,
    faults: Iterable[str] = (),
    offsets_us: Iterable[int] = OFFSETS_US,
    wait_us: int = WAIT_US,
    max_runs: int | None = None,
    shrink: bool = True,
) -> DiffResult:
    """Differential search on ``scenario`` across Python interpreters ``env_a`` and ``env_b``."""
    with (
        open_worker(env_a, scenario, seed=seed) as worker_a,
        open_worker(env_b, scenario, seed=seed) as worker_b,
    ):
        start = case if case is not None else worker_a.default_case
        return diff_runs(
            start,
            worker_a.run,
            worker_b.run,
            aspects=aspects,
            variables=variables,
            faults=faults,
            offsets_us=offsets_us,
            wait_us=wait_us,
            max_runs=max_runs,
            shrink=shrink,
            label_a=worker_a.label,
            label_b=worker_b.label,
        )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(2)
    _serve(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 0)
