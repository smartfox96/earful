"""Sampling uses the scenario seed and the perturbations reached by the baseline."""

import copy
import random

import pytest

from earful.core import case as cases
from earful.core.case import Variable
from earful.core.search import explore
from earful.core.search.random_search import sample_random_candidates
from earful.core.shrink_diff import moved_times


def _case():
    return {
        "schema": cases.SCHEMA,
        "scenario": "demo:case",
        "seed": 7,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Book it.",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
        ],
        "delays": [],
        "faults": [],
        "hangup_us": None,
        "settings": {},
        "contracts": {},
    }


def test_samples_are_deterministic_compatible_and_extend_the_same_sequence():
    case = _case()
    original = copy.deepcopy(case)
    events = [
        {
            "kind": "llm.response",
            "t_us": 2_000_000,
            "data": {"call": 1, "ttft_us": 100_000, "duration_us": 300_000},
        },
        {"kind": "effect.requested", "t_us": 2_200_000, "data": {"request": 1, "latency_us": 0}},
    ]

    def sample(n):
        return sample_random_candidates(
            case,
            events,
            ("llm.ttft", "speech.end", "speech.stt_delay", cases.HANGUP),
            ("backend.timeout", "backend.drop", "stt.revise"),
            samples=n,
            wait_us=1_000_000,
            delay_limit_us=10_000_000,
        )

    first = sample(60)
    random.random()
    assert first == sample(60)
    assert sample(20) == first[: len(sample(20))]
    assert original == case
    assert all(not cases.validate(c.case) for c in first)
    assert len({cases.canonical(c.case) for c in first}) == len(first)
    assert any(len(c.case["faults"]) == 2 for c in first)
    assert any("speech.end" in c.base for c in first)
    assert any("speech.stt_delay" in c.base for c in first)
    assert any("user.hangup" in c.base for c in first)


@pytest.mark.parametrize("value", [-1, True, 1.5, "2"])
def test_invalid_sample_count_is_refused_before_running(value):
    def run(_data):
        pytest.fail("invalid search ran the scenario")

    with pytest.raises(ValueError, match="random is a number of samples"):
        explore(_case(), run, random=value)


def test_shrink_can_settle_a_moved_stt_delay():
    case = _case()
    variant = cases.with_value(case, Variable("speech.stt_delay", 0), 750_000)
    assert variant is not None
    assert moved_times(case, variant) == [Variable("speech.stt_delay", 0)]


def test_shrinking_does_not_add_a_trial_to_the_search_counts():
    from test_search import BOOK, WINDOW, a_case, answers

    from earful.core.predicate import Predicate

    def fails(case):
        return {f["of"] for f in case["faults"]} == {"stt.revise", "backend.timeout"}

    plans = []
    found = explore(
        a_case(BOOK, WINDOW),
        answers(fails),
        variables=("speech.position",),
        faults=("stt.revise", "backend.timeout"),
        random=12,
        planned=plans.append,
    )
    predicate = Predicate.parse("A2/rule")
    assert predicate in found.shrunk
    assert len(found.tried) == plans[0].cases
    (broken,) = [one for one in found.breaks(windows=False) if one.predicate == predicate]
    assert broken.candidates == sum(fails(trial.candidate.case) for trial in found.tried)
    assert broken.example == found.shrunk[predicate].case
