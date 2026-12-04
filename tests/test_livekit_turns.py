"""Relative turns on the installed LiveKit release."""

import pytest

pytest.importorskip("livekit.agents")

import test_turns

from earful import livekit
from earful.livekit import cases


def test_turn_without_an_opening_greeting_and_undeclared_retirement():
    test_turns.check_turn_without_an_opening_greeting_and_undeclared_retirement(livekit, cases)


def test_sequential_turn_follows_a_tool_result_and_barge_in_offsets_playout():
    test_turns.check_sequential_turn_follows_a_tool_result_and_barge_in_offsets_playout(
        livekit, cases
    )


def test_record_calibrates_against_each_live_reply_once(earful, tmp_path):
    test_turns.check_record_calibrates_against_each_live_reply_once(
        livekit, cases, earful, tmp_path
    )
