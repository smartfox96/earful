"""Seeded sampling finds a failure that requires three simultaneous changes."""

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

from earful.core import backend as backends
from earful.core import case as cases
from earful.core.predicate import Predicate
from earful.core.search.placer import DEFAULT_VARIABLES
from earful.livekit import Case, Intent, ScriptedModel, UserSpeech, explore, tool_returned


def compound_retry():
    class Host(lk.Agent):
        @lk.function_tool
        async def book(self) -> str:
            """Reserve four seats."""
            active = backends.active()
            assert active is not None
            events = active._ledger.events
            revised = any(
                e["kind"] == "provider.fault_injected" and e["data"]["of"] == "stt.revise"
                for e in events
            )
            slow = any(
                e["kind"] == "llm.response" and e["data"]["ttft_us"] >= 800_000 for e in events
            )
            key = "four-seats"
            try:
                return await backends.effect("booking", {"party": 4}, key=key, latency=0.2)
            except backends.BackendTimeout:
                retry_key = None if revised and slow else key
                return await backends.effect("booking", {"party": 4}, key=retry_key, latency=0.2)

    return Case(
        "compound-retry",
        agent=lambda: Host(instructions="Book tables."),
        speeches=[UserSpeech(0.2, 1.0, "Please book four seats.")],
        policy=ScriptedModel()
        .when(tool_returned("book"), say="Done.")
        .otherwise(call=("book", {})),
        intents=[Intent("booking", tools=("book",))],
        backend_mode="keyed",
    )


@pytest.mark.slow
def test_random_search_discovers_and_minimizes_a_three_way_retry():
    target = Predicate.parse("A2/rule")
    reference = f"{__name__}:compound_retry"
    faults = ("backend.error", "backend.timeout", "backend.drop", "stt.revise", "tts.burst")
    options = {"seed": 7, "faults": faults}
    assert target not in explore(reference, workers=0, **options).predicates()
    assert target not in explore(reference, workers=0, pairs=True, **options).predicates()

    options.update(variables=(*DEFAULT_VARIABLES, "speech.stt_delay"), random=60)
    inline = explore(reference, workers=0, **options)
    parallel = explore(reference, workers=2, **options)
    assert inline.shrunk[target].complete
    reduced = inline.shrunk[target]
    assert len(reduced.differences) == 3
    assert {f["of"] for f in reduced.case["faults"]} == {"stt.revise", "backend.timeout"}
    assert [d["of"] for d in reduced.case["delays"]] == ["llm.ttft"]
    assert [(cases.canonical(t.candidate.case), t.outcome.hash) for t in inline.tried] == [
        (cases.canonical(t.candidate.case), t.outcome.hash) for t in parallel.tried
    ]
    found = next(b for b in inline.breaks() if b.predicate == target)
    assert found.example == reduced.case and list(found.windows) == reduced.windows
