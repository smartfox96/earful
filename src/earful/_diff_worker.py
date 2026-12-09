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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from typing import IO, Any

from .core import case as cases
from .core.diff import DiffResult, diff_runs
from .core.search import DEFAULT_VARIABLES, OFFSETS_US, WAIT_US, CaseRefused, Run
from .core.search.random_search import check_samples
from .scripted import patches


def _framework_info(adapter: Any) -> dict[str, Any]:
    """Read framework name and version from ``adapter`` without executing a case."""
    env = adapter.scenario.environment()
    for name in ("livekit-agents", "pipecat-ai"):
        if name in env:
            return {"name": name, "version": env[name]}
    return {}


def _serve(reference: str, seed: int) -> None:
    """Worker loop: read case JSON lines on stdin, write ledger JSON lines on stdout."""
    with patches.scope():
        _serve_cases(reference, seed)


def _serve_cases(reference: str, seed: int) -> None:
    sys.stdout.flush()
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    protocol_out = os.fdopen(protocol_fd, "w", encoding="utf-8")
    try:
        with contextlib.redirect_stdout(sys.stderr):
            patches.setattr(logging.getLogger("livekit"), "propagate", False)
            here = os.getcwd()
            if here not in sys.path:
                patches.insert(sys.path, 0, here)
            from . import _adapters

            adapter, source = _adapters.select(reference)
            framework = _framework_info(adapter)

        def send(payload: dict[str, Any]) -> None:
            protocol_out.write(json.dumps(payload, separators=(",", ":")) + "\n")
            protocol_out.flush()

        default_case: cases.Case | None = None
        send({"ok": True, "framework": framework})
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            req = json.loads(line)
            req_id = req.get("id")
            cmd = req.get("cmd")
            if cmd == "quit":
                break
            id_field = {"id": req_id} if req_id is not None else {}
            if cmd == "default":
                try:
                    if default_case is None:
                        with contextlib.redirect_stdout(sys.stderr):
                            default_case = source.default(seed)
                    send({"ok": True, "default": default_case, **id_field})
                except CaseRefused as exc:
                    send({"ok": False, "refused": str(exc), **id_field})
                except Exception as exc:  # noqa: BLE001
                    send({"ok": False, "error": f"{type(exc).__name__}: {exc}", **id_field})
                continue
            case_data = req["case"]
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    events = source.run(case_data)
                send({"ok": True, "events": events, **id_field})
            except CaseRefused as exc:
                send({"ok": False, "refused": str(exc), **id_field})
            except Exception as exc:  # noqa: BLE001
                send({"ok": False, "error": f"{type(exc).__name__}: {exc}", **id_field})
    finally:
        protocol_out.close()


def _spawn_proc(
    python: str | Path, scenario: str, seed: int, err_file: IO[str]
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    env = {**os.environ, "LOGURU_LEVEL": "WARNING"}
    proc = subprocess.Popen(
        [str(python), "-B", "-m", "earful._diff_worker", scenario, str(seed)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=err_file,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    hello = proc.stdout.readline()
    if not hello:
        err_file.flush()
        err_file.seek(0)
        raise RuntimeError(f"worker {python} exited before startup: {err_file.read().strip()}")
    msg = json.loads(hello)
    if not msg.get("ok"):
        raise RuntimeError(f"worker {python} failed startup: {msg}")
    return proc, msg.get("framework") or {}


def _shutdown_proc(proc: subprocess.Popen[str]) -> None:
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


class VenvWorker:
    """Runs cases sequentially inside a target Python interpreter with one-time import cost."""

    def __init__(
        self,
        python: str | Path,
        proc: subprocess.Popen[str],
        err_file: IO[str],
        framework: dict[str, Any],
        *,
        scenario: str | None = None,
        seed: int = 0,
    ) -> None:
        self.python = str(python)
        self._proc = proc
        self._err_file = err_file
        self.framework = framework
        self._scenario = scenario
        self._seed = seed
        self._next_id = 0
        self._crashes = 0
        self._default_case: cases.Case | None = None

    @property
    def label(self) -> str:
        name = self.framework.get("name")
        ver = self.framework.get("version")
        return f"{name} {ver}" if name and ver else self.python

    def _read_err(self) -> str:
        self._err_file.flush()
        self._err_file.seek(0)
        return self._err_file.read().strip()

    def _restart(self) -> None:
        if self._scenario is None:
            return
        _shutdown_proc(self._proc)
        self._proc, self.framework = _spawn_proc(
            self.python, self._scenario, self._seed, self._err_file
        )

    def _rpc(self, payload: dict[str, Any], *, _retried: bool = False) -> dict[str, Any]:
        if (
            hasattr(self._proc, "poll")
            and self._proc.poll() is not None
            and self._scenario is not None
        ):
            if self._crashes >= 2:
                raise RuntimeError(f"worker {self.python} crashed repeatedly: {self._read_err()}")
            self._restart()
        self._next_id += 1
        req_id = self._next_id
        wire = {**payload, "id": req_id}
        proc = self._proc
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(json.dumps(wire, separators=(",", ":")) + "\n")
            proc.stdin.flush()
            reply = proc.stdout.readline()
        except OSError as exc:
            reply = ""
            if not self._read_err():
                raise RuntimeError(f"worker {self.python} pipe failed: {exc}") from exc
        if not reply:
            self._crashes += 1
            stderr = self._read_err()
            if self._scenario is not None and self._crashes < 2:
                with contextlib.suppress(RuntimeError, OSError):
                    self._restart()
            raise RuntimeError(f"worker {self.python} exited mid-run: {stderr}")
        try:
            msg: dict[str, Any] = json.loads(reply)
        except json.JSONDecodeError as exc:
            if not _retried and self._scenario is not None:
                self._restart()
                return self._rpc(payload, _retried=True)
            raise RuntimeError(f"worker {self.python} wrote invalid protocol line: {exc}") from exc
        if msg.get("id") != req_id:
            if not _retried and self._scenario is not None:
                self._restart()
                return self._rpc(payload, _retried=True)
            raise RuntimeError(
                f"worker {self.python} protocol desync: expected id {req_id}, got {msg.get('id')!r}"
            )
        if msg.get("ok"):
            return msg
        if "refused" in msg:
            raise CaseRefused(msg["refused"])
        raise RuntimeError(msg.get("error", "worker error"))

    @property
    def default_case(self) -> cases.Case:
        """Lazily fetch the scenario's default case only when needed."""
        if self._default_case is None:
            self._default_case = dict(self._rpc({"cmd": "default"})["default"])
        return self._default_case

    def run(self, case: cases.Case) -> list[dict[str, Any]]:
        return list(self._rpc({"case": case})["events"])


@contextlib.contextmanager
def open_worker(python: str | Path, scenario: str, *, seed: int = 0) -> Iterator[VenvWorker]:
    """Start a persistent diff worker subprocess and shut it down cleanly on exit."""
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as err_file:
        proc, framework = _spawn_proc(python, scenario, seed, err_file)
        worker = VenvWorker(python, proc, err_file, framework, scenario=scenario, seed=seed)
        try:
            yield worker
        finally:
            _shutdown_proc(worker._proc)


def diff_environments(
    scenario: str,
    env_a: str | Path,
    env_b: str | Path,
    *,
    case: cases.Case | None = None,
    seed: int = 0,
    aspects: Sequence[str] = ("effects",),
    variables: Iterable[str] = DEFAULT_VARIABLES,
    faults: Iterable[str] | None = (),
    fault_profile: str | None = None,
    offsets_us: Iterable[int] = OFFSETS_US,
    wait_us: int = WAIT_US,
    max_runs: int | None = None,
    shrink: bool = True,
    random: int = 0,
    workers: int | None = None,
) -> DiffResult:
    """Differential search on ``scenario`` across Python interpreters ``env_a`` and ``env_b``."""
    check_samples(random)
    if workers is not None and workers < 0:
        raise ValueError(f"workers must be nonnegative; got {workers}")
    count = workers or 1
    with contextlib.ExitStack() as stack:

        def group(python: str | Path) -> tuple[VenvWorker, Run]:
            available: Queue[VenvWorker] = Queue()
            members = [
                stack.enter_context(open_worker(python, scenario, seed=seed)) for _ in range(count)
            ]
            for worker in members:
                available.put(worker)

            def run(data: cases.Case) -> list[dict[str, Any]]:
                member = available.get()
                try:
                    return member.run(data)
                finally:
                    available.put(member)

            return members[0], run

        worker_a, run_a = group(env_a)
        worker_b, run_b = group(env_b)
        each_a = each_b = None
        if count > 1:
            each_a = stack.enter_context(ThreadPoolExecutor(max_workers=count)).map
            each_b = stack.enter_context(ThreadPoolExecutor(max_workers=count)).map
        start = case if case is not None else worker_a.default_case
        return diff_runs(
            start,
            run_a,
            run_b,
            random=random,
            each_a=each_a,
            each_b=each_b,
            aspects=aspects,
            variables=variables,
            faults=faults,
            fault_profile=fault_profile,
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
