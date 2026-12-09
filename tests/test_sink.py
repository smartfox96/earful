"""The clocked sink on its own: sample accounting, validity counters, pause semantics."""

import asyncio
import contextvars
from array import array

import pytest

pytest.importorskip("livekit.agents")

from livekit import rtc

from earful.core.ledger import Ledger
from earful.livekit.cases import CASES
from earful.livekit.harness import run_case
from earful.livekit.providers import record_errors_in, stop_recording_errors
from earful.livekit.sink import ClockedSink
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.provider_errors import is_provider_error, scripted_call
from earful.scripted.voice import StampTable, encode

RATE = 24000


def _frame(*runs, rate=RATE):
    """An audio frame made of (stamp, sample count) runs, each the start of that word."""
    pcm = array("h")
    for stamp, count in runs:
        pcm.extend(encode(stamp, count))
    return rtc.AudioFrame(
        data=pcm.tobytes(), sample_rate=rate, num_channels=1, samples_per_channel=len(pcm)
    )


def _sink(words, *, rate=RATE):
    """A sink and its ledger, with ``words`` (sample counts) registered as stamps 1, 2, ..."""
    ledger = Ledger(now_us, run="test")
    table = StampTable(sample_rate=rate)
    for index, samples in enumerate(words):
        table.add(1, index, f"w{index + 1}", samples)
    return ClockedSink(ledger, table), ledger


def _kinds(ledger):
    return [e["kind"] for e in ledger.events]


def test_a_sample_of_no_known_word_is_a_stamp_error():
    async def main():
        sink, _ = _sink([2400])
        await sink.capture_frame(_frame((1, 2399), (99, 1)))  # word 99 was never synthesized
        sink.flush()
        await asyncio.sleep(0.2)
        return sink.stamp_errors

    assert run_virtual(main) == 1


def test_a_change_of_sample_rate_mid_segment_is_a_stamp_error():
    async def main():
        sink, _ = _sink([2400])
        await sink.capture_frame(_frame((1, 1200)))
        await sink.capture_frame(_frame((1, 1200), rate=16000))
        return sink.stamp_errors

    assert run_virtual(main) == 1


def test_streaming_gaps_pause_playout_without_moving_word_completion_times():
    async def main():
        sink, ledger = _sink([2400, 2400, 2400])
        await sink.capture_frame(_frame((1, 2400)))  # 0.1 s of audio
        await asyncio.sleep(0.1)
        await sink.capture_frame(_frame((2, 2400)))  # exactly on time
        await asyncio.sleep(0.3)
        await sink.capture_frame(_frame((3, 2400)))  # playback was silent for 0.2 s
        sink.flush()
        await asyncio.sleep(0.1)
        return sink.underruns, ledger.events

    underruns, events = run_virtual(main)
    assert underruns == 0
    done = events[-1]
    assert done["kind"] == "playout.finished"
    assert done["data"]["words_played"] == [1, 2, 3]
    assert done["data"]["words_completed_us"] == [100_000, 200_000, 500_000]
    assert len([e for e in events if e["kind"] == "playout.started"]) == 1


def test_a_cleared_output_stays_paused_until_it_is_resumed():
    """Pause belongs to the output, as in the framework's room output."""

    async def main():
        sink, ledger = _sink([2400, 2400])
        await sink.capture_frame(_frame((1, 2400)))
        await asyncio.sleep(0.05)
        sink.pause()
        sink.pause()  # the framework repeats itself; nothing new to record
        sink.clear_buffer()
        await sink.capture_frame(_frame((2, 2400)))
        await asyncio.sleep(1.0)
        waiting = _kinds(ledger)
        sink.resume()
        return waiting, ledger.events

    waiting, events = run_virtual(main)
    assert waiting == [
        "playout.started",
        "sink.pause",
        "playout.paused",
        "sink.clear",
        "playout.finished",
    ]
    assert [e["kind"] for e in events[5:]] == ["sink.resume", "playout.started"]
    assert events[-1]["data"]["segment"] == 2
    assert events[-1]["t_us"] == 1_050_000


def test_a_sample_counts_once_it_has_played_in_full():
    """At 44.1 kHz a sample lasts 22.68 us, so a 100-sample word is complete at 2268 us.
    One microsecond earlier it is cut, with 99 samples consumed."""

    async def run(clear_after):
        sink, ledger = _sink([100, 341], rate=44100)
        await sink.capture_frame(_frame((1, 100), (2, 341), rate=44100))
        await asyncio.sleep(clear_after)
        sink.clear_buffer()
        return ledger.events[-1]["data"]

    before = run_virtual(lambda: run(0.002267))
    assert before["words_played"] == [] and before["word_cut"] == 1
    assert before["word_cut_samples"] == 99
    at = run_virtual(lambda: run(0.002268))
    assert at["words_played"] == [1] and at["words_completed_us"] == [2268]
    assert at["word_cut"] is None  # the next sample has not finished playing


def _a_bug(*args, **kwargs):
    raise KeyError("a bug in Earful")


_RECORDED = ["the scripted output raised KeyError: 'a bug in Earful'"]


@pytest.mark.parametrize("broken", ["_open_segment", "_take", "_finish"])
def test_an_exception_inside_the_sink_makes_the_run_invalid(monkeypatch, broken):
    """``_take`` runs as a frame arrives, ``_finish`` on the timer that ends a segment."""
    monkeypatch.setattr(ClockedSink, broken, _a_bug)
    result = run_case(CASES["barge_in_mid_word"](), require_valid=False)
    assert result.invalid == [f"harness error: {_RECORDED[0]}"]


def test_a_sink_error_is_known_outside_the_context_that_raised_it():
    errors = []
    token = record_errors_in(errors)
    try:
        with pytest.raises(KeyError) as raised:
            scripted_call("output")(_a_bug)()
    finally:
        stop_recording_errors(token)
    assert errors == _RECORDED
    # Python 3.10 and 3.11 run the loop's exception handler in an unrelated context.
    assert contextvars.Context().run(is_provider_error, raised.value)


@pytest.mark.parametrize("command", ["flush", "clear_buffer", "pause", "resume"])
def test_an_exception_as_the_framework_commands_the_sink_is_recorded(monkeypatch, command):
    async def main():
        errors = []
        token = record_errors_in(errors)
        sink, _ = _sink([2400])
        if command == "resume":
            sink.pause()
        monkeypatch.setattr(sink, "_command", _a_bug)
        with pytest.raises(KeyError):
            getattr(sink, command)()
        stop_recording_errors(token)
        return errors

    assert run_virtual(main) == _RECORDED


class _Late(ClockedSink):
    def _begin(self, start):
        asyncio.get_running_loop().call_later(0.01, start)

    def _obey(self, action):
        asyncio.get_running_loop().call_later(0.01, action)


@pytest.mark.parametrize("late", ["start", "clear", "pause"])
def test_an_exception_in_a_start_or_a_stop_the_sink_delays_is_recorded(monkeypatch, late):
    async def main():
        errors = []
        token = record_errors_in(errors)
        ledger = Ledger(now_us, run="test")
        table = StampTable(sample_rate=RATE)
        table.add(1, 0, "w1", 2400)
        sink = _Late(ledger, table)
        if late == "start":
            monkeypatch.setattr(sink, "_utterances", _a_bug)
        await sink.capture_frame(_frame((1, 2400)))
        await asyncio.sleep(0.02)  # started, unless starting is what breaks
        if late == "clear":
            monkeypatch.setattr(sink, "_finish", _a_bug)
            sink.clear_buffer()
        if late == "pause":
            monkeypatch.setattr(sink, "_pause", _a_bug)
            sink.pause()
        await asyncio.sleep(0.02)
        stop_recording_errors(token)
        return errors

    assert run_virtual(main) == _RECORDED


def test_an_exception_as_a_segment_runs_out_is_recorded(monkeypatch):
    async def main():
        errors = []
        token = record_errors_in(errors)
        sink, _ = _sink([2400])
        await sink.capture_frame(_frame((1, 2400)))
        sink.flush()
        monkeypatch.setattr(sink, "_finish", _a_bug)
        await asyncio.sleep(0.2)  # the segment's audio ends on a timer
        stop_recording_errors(token)
        return errors

    assert run_virtual(main) == _RECORDED


def test_a_segment_at_another_sample_rate_than_the_voices_is_a_stamp_error():
    """A word's sample count is at the voice's rate, so a whole segment resampled is altered."""

    async def main(rate):
        sink, _ = _sink([2400])
        await sink.capture_frame(_frame((1, 2400), rate=rate))
        return sink.stamp_errors

    assert run_virtual(lambda: main(RATE)) == 0
    assert run_virtual(lambda: main(16000)) == 1


@pytest.mark.parametrize("second, errors", [(2400, 0), (2399, 1)])
def test_a_word_that_reaches_the_sink_with_audio_missing_is_a_stamp_error(second, errors):
    """Three words of 0.1 s. The one in the middle arrives whole, or a sample short."""

    async def main():
        sink, ledger = _sink([2400, 2400, 2400])
        await sink.capture_frame(_frame((1, 2400), (2, second), (3, 2400)))
        sink.flush()
        await asyncio.sleep(0.4)
        return sink.stamp_errors, ledger.events[-1]["data"]["words_played"]

    assert run_virtual(main) == (errors, [1, 2, 3] if not errors else [1, 3])
