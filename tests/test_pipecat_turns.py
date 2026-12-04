"""Relative turns on the installed Pipecat release."""

import pytest

pytest.importorskip("pipecat")

import test_turns

from earful import pipecat
from earful.pipecat import cases


def test_turn_without_an_opening_greeting_and_undeclared_retirement():
    test_turns.check_turn_without_an_opening_greeting_and_undeclared_retirement(pipecat, cases)


def test_sequential_turn_follows_a_tool_result_and_barge_in_offsets_playout():
    test_turns.check_sequential_turn_follows_a_tool_result_and_barge_in_offsets_playout(
        pipecat, cases
    )


def test_record_calibrates_against_each_live_reply_once(earful, tmp_path):
    test_turns.check_record_calibrates_against_each_live_reply_once(
        pipecat, cases, earful, tmp_path
    )
