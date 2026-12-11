"""The virtual clock under a LiveKit session: what makes a run invalid, and what a run leaves."""

import asyncio
import contextlib
import dataclasses
import datetime
import gc
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from pydantic import BaseModel, Field, TypeAdapter

from earful.livekit.cases import CASES
from earful.livekit.harness import Case, InvalidRun, run_case
from earful.scripted.clock import WALL_CLOCK_EPOCH, patch_report, run_virtual
from earful.scripted.model import Reply, ToolCall
from earful.scripted.world import UserSpeech


async def _nothing():
    return None


def test_a_model_that_cannot_be_patched_is_reported_and_makes_a_run_invalid():
    class Unbuilt(BaseModel):
        at: float = Field(default_factory=time.time)
        other: "NotDefinedYet"  # pydantic cannot build the model until this name exists

    try:
        run_virtual(_nothing)
        (unpatched,) = patch_report().unpatched
        assert unpatched.endswith("Unbuilt.at")
        with pytest.raises(InvalidRun, match=r"Unbuilt\.at reads the wall clock"):
            run_case(CASES["barge_in_mid_word"]())
    finally:
        NotDefinedYet = int
        Unbuilt.model_rebuild()

    async def main():
        await asyncio.sleep(2)
        return Unbuilt(other=1).at

    assert run_virtual(main) == WALL_CLOCK_EPOCH + 2
    assert patch_report().unpatched == []
    assert not run_case(CASES["barge_in_mid_word"]()).invalid


def _a_tool_that_awaits(wait):
    """A case whose only tool awaits ``wait()``, with the session's timers running beside it."""

    class Agent(lk.Agent):
        def __init__(self):
            super().__init__(instructions="You look things up.")

        @lk.function_tool
        async def look_up(self) -> str:
            """Look something up."""
            return await wait()

    def policy(items):
        if any(item["type"] == "function_call_output" for item in items):
            return Reply(text="Found it.")
        return Reply(text="One moment.", tool_calls=(ToolCall("look_up", "{}"),))

    return Case(
        name="real_work",
        agent=Agent,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Look it up.")],
        policy=policy,
    )


_STARTED: list[object] = []  # the threads and child processes the tools below leave behind


async def _a_thread_that_answers():
    loop = asyncio.get_running_loop()
    answer = loop.create_future()

    def work():
        time.sleep(0.03)
        with contextlib.suppress(RuntimeError):  # the run is over by then, and its loop closed
            loop.call_soon_threadsafe(answer.set_result, "found")

    _STARTED.append(threading.Thread(target=work))
    _STARTED[-1].start()
    return await answer


async def _a_thread_that_is_polled():
    found = []
    _STARTED.append(threading.Thread(target=lambda: (time.sleep(0.03), found.append("found"))))
    _STARTED[-1].start()
    while not found:
        await asyncio.sleep(0.01)
    return found[0]


async def _a_child_process():
    child = await asyncio.create_subprocess_exec("/bin/sleep", "0.05")
    _STARTED.append(child)
    await child.wait()
    return "found"


async def _a_file_descriptor():
    loop = asyncio.get_running_loop()
    answer = loop.create_future()
    reading, writing = os.pipe()  # nothing is ever written: the tool waits on the descriptor
    loop.add_reader(reading, answer.set_result, "found")
    try:
        return await answer
    finally:
        loop.remove_reader(reading)
        os.close(reading)
        os.close(writing)


def _tidy_up():
    for started in _STARTED:
        if isinstance(started, threading.Thread):
            started.join()
        else:
            started._transport.close()  # kills a child the cancelled tool left running
    _STARTED.clear()
    for thread in threading.enumerate():
        if thread.name.startswith("asyncio-waitpid"):
            thread.join()


@pytest.mark.parametrize(
    "wait, left",
    [
        (_a_thread_that_answers, "threads started: 1"),
        (_a_thread_that_is_polled, "threads started: 1"),
        (_a_child_process, "child processes started: 1"),
        (_a_file_descriptor, "file descriptors watched: 1"),
    ],
)
def test_a_tool_that_waits_on_work_in_real_time_makes_the_run_invalid(wait, left):
    try:
        result = run_case(_a_tool_that_awaits(wait), require_valid=False)
    finally:
        _tidy_up()
    # The tool may also still be running when the run stops waiting: work that left the
    # clock answers at a real time, which the virtual clock has passed.
    (counts,) = [
        reason
        for reason in result.invalid
        if reason.startswith("harness error: work left the virtual clock (")
    ]
    assert left in counts
    assert result.events[-1]["data"]["executor_calls"] == 0


def test_a_tool_that_waits_only_on_the_virtual_clock_leaves_the_run_valid():
    async def wait():
        asyncio.get_running_loop().call_soon_threadsafe(lambda: None)  # from the loop's thread
        await asyncio.sleep(3)
        return "found"

    result = run_case(_a_tool_that_awaits(wait))
    assert result.invalid == []
    assert [e["t_us"] for e in result.events if e["kind"] == "tool.returned"] == [5_000_000]


_REAL_NOW = time.time  # rebound during virtual runs like ``from time import time``
_CAPTURED_NOW = (time.time,)  # captured in a container before the run


@dataclasses.dataclass
class _Record:
    at: float = dataclasses.field(default_factory=time.time)


class _Inner(BaseModel):
    at: float = Field(default_factory=time.time)


class _Outer(BaseModel):
    inner: _Inner


_BUILT_BEFORE = TypeAdapter(_Inner)


def test_the_reads_the_clock_cannot_reach_return_real_time_and_the_run_is_valid():
    """The reads ``docs/compatibility.md`` lists as real. A change here changes that list."""
    seen = {}

    async def wait():
        seen["datetime.now"] = (
            datetime.datetime.now().replace(tzinfo=datetime.timezone.utc).timestamp()
        )
        seen["a direct module-level import"] = _REAL_NOW()
        seen["a reference captured in a container before the run"] = _CAPTURED_NOW[0]()
        seen["a dataclass default"] = _Record().at
        seen["a validator built before the run"] = _BUILT_BEFORE.validate_python({}).at
        seen["a model built from a dict inside another"] = _Outer(inner={}).inner.at
        seen["time.time"] = time.time()
        return "found"

    assert run_case(_a_tool_that_awaits(wait)).invalid == []
    assert seen.pop("time.time") < WALL_CLOCK_EPOCH + 60
    assert seen.pop("datetime.now") < WALL_CLOCK_EPOCH + 60
    assert seen.pop("a direct module-level import") < WALL_CLOCK_EPOCH + 60
    assert seen and all(abs(at - time.time()) < 60 for at in seen.values()), seen


@pytest.mark.parametrize("virtual", [True, False])
def test_a_run_started_inside_a_running_loop_is_refused_in_one_line(virtual, recwarn):
    async def inside():
        return run_case(CASES["barge_in_mid_word"](), virtual=virtual)

    with pytest.raises(RuntimeError, match="cannot be started from inside a running one") as no:
        asyncio.run(inside())
    assert "\n" not in str(no.value)
    gc.collect()  # a coroutine made and never run would warn as it is collected
    assert [str(w.message) for w in recwarn if "never awaited" in str(w.message)] == []


def test_a_session_leaves_the_random_module_as_it_found_it():
    random.seed(123)
    before = random.getstate()
    run_case(CASES["barge_in_mid_word"](), seed=3)
    assert random.getstate() == before


def test_a_span_reads_the_clock_without_moving_it():
    from opentelemetry.sdk import trace as otel  # livekit-agents depends on it

    async def main():
        time.time()
        before = time.time()
        for _ in range(5):
            otel.time_ns()  # what a span reads as it starts and ends
        return before, time.time()

    before, after = run_virtual(main)
    assert round((after - before) * 1_000_000) == 1


def _held_open(seconds):
    class Holds(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You look things up.")

        @lk.function_tool
        async def look_up(self) -> str:
            """Look it up."""
            time.sleep(seconds)  # noqa: ASYNC251 - blocks this run's thread in real time
            return f"looked up at {time.time():.3f}"

    return Case(
        name="held_open",
        agent=Holds,
        speeches=[UserSpeech(start=0.5, end=1.5, transcript="Please look it up.")],
        policy=lambda items: (
            Reply(text="Done.")
            if any(i["type"] == "function_call_output" for i in items)
            else Reply(text="One moment.", tool_calls=(ToolCall("look_up", "{}"),))
        ),
    )


def two_runs_on_two_threads():
    """In a process of its own: the stand-ins a run installs may outlive it here."""
    import json
    import sys

    real_time, real_start = time.time, threading.Thread.start
    said = {"alone": run_case(_held_open(0), require_valid=False).hash}

    def run(name, seconds, after):
        time.sleep(after)
        try:
            said[name] = run_case(_held_open(seconds), require_valid=False).hash
        except RuntimeError as exc:
            said[name] = str(exc)

    threads = [
        threading.Thread(target=run, args=("first", 2.0, 0.0)),  # each blocks for 2 s
        threading.Thread(target=run, args=("second", 2.0, 0.2)),  # so the two overlap
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    restored = time.time is real_time and threading.Thread.start is real_start
    json.dump({"said": said, "restored": restored}, sys.stdout)


@pytest.mark.slow
def test_a_run_beside_another_on_another_thread_is_refused_and_the_first_is_untouched():
    done = subprocess.run(
        [sys.executable, "-c", "import test_livekit_clock as t; t.two_runs_on_two_threads()"],
        cwd=Path(__file__).parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    said = json.loads(done.stdout.strip().splitlines()[-1])
    assert said["said"]["first"] == said["said"]["alone"]
    assert said["said"]["second"].startswith("another Earful run is in progress on another thread")
    assert said["restored"]


@pytest.mark.parametrize(
    "daemon,wake,reason",
    [
        (True, False, None),
        (False, False, "threads started: 1"),
        (True, True, "wake-ups from another thread: 1"),
    ],
)
def test_case_allows_only_passive_daemon_threads(daemon, wake, reason):
    async def work():
        loop = asyncio.get_running_loop()
        worker = threading.Thread(
            target=lambda: loop.call_soon_threadsafe(lambda: None) if wake else None, daemon=daemon
        )
        worker.start()
        worker.join()
        return "found"

    case = _a_tool_that_awaits(work)
    case.allow_daemon_threads = True
    result = run_case(case, require_valid=False)
    assert result.report.valid is (reason is None)
    if reason:
        assert any(reason in error for error in result.invalid)


def test_case_runs_to_thread_inline_in_a_tool():
    async def work():
        loop = asyncio.get_running_loop()
        before = loop.time()
        assert await asyncio.to_thread(threading.get_ident) == threading.get_ident()
        assert loop.time() == before
        return "found"

    result = run_case(_a_tool_that_awaits(work))
    assert result.executor_calls == 0 and result.invalid == []


def test_recording_allows_completer_sockets_and_blocks_tool_sockets(monkeypatch, tmp_path):
    import errno
    import socket

    from earful.livekit import record

    delegated = []
    monkeypatch.setattr(socket.socket, "connect", lambda sock, address: delegated.append(address))

    async def work():
        with socket.socket() as sock, pytest.raises(OSError) as exc:
            sock.connect(("127.0.0.1", 4001))
        assert exc.value.errno == errno.ENETUNREACH
        return "found"

    case = _a_tool_that_awaits(work)

    def complete(items):
        with socket.socket() as sock:
            sock.connect(("127.0.0.1", 4000))
        return case.policy(items)

    path = tmp_path / "reply.json"
    with pytest.raises(InvalidRun, match="synchronous socket connect to 127.0.0.1:4001") as invalid:
        record(case, path, completer=complete)
    (reason,) = invalid.value.reasons
    assert "harness error: work left the virtual clock: synchronous socket connect" in reason
    assert "test_livekit_clock.py:" in reason and 'target="myapp.services:Client.write"' in reason
    assert delegated == [("127.0.0.1", 4000)] * 2
    assert not path.exists()
