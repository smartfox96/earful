"""Test a retrieved answer, its interruption and a follow-up ticket."""

from agent import ANSWER, ARTICLE, DocsAgent, Tickets

from earful import expect
from earful.livekit import Case, Effect, ScriptedModel, Turn, tool_succeeded, user_said

RETRIEVAL_BEFORE_ANSWER = expect(
    "the assistant retrieves the article before speaking",
    expect.before(
        expect.event("tool.returned", name="search_docs"), expect.event("playout.started")
    ),
)


def conversation() -> Case:
    return Case(
        "docs-qa",
        agent=DocsAgent,
        speeches=[
            Turn("How does key rotation work?"),
            Turn("Skip to the grace period, and flag that page as outdated.", barge_in=0.9),
        ],
        policy=(
            ScriptedModel()
            .when(
                tool_succeeded("flag_outdated_doc"),
                say="The grace period is seven days. I flagged the page for review.",
                claims=["flag-doc"],
            )
            .when(user_said("flag"), call=("flag_outdated_doc", {"article_id": ARTICLE}))
            .when(tool_succeeded("search_docs"), say=ANSWER)
            .otherwise(call=("search_docs", {"topic": "key rotation"}))
        ),
        effects={
            "flag_outdated_doc": Effect(
                "flag-doc",
                target=(Tickets, "file"),
                key=lambda args: args["idempotency_key"],
            ),
        },
        backend_mode="keyed",
    )


def test_qa_barge_in_and_followup(earful):
    result = earful.run(conversation)
    result.assert_contracts(require=["M1", "M2", "L1", "L2", "A2", "A3"])
    # The first reply is cut, and the answer after the interruption plays in full.
    cut, followup = [e["data"] for e in result.events if e["kind"] == "playout.finished"]
    assert cut["interrupted"] and ANSWER.startswith(cut["text_played"])
    assert 0 < len(cut["text_played"]) < len(ANSWER)
    assert "seven days" in followup["text_played"] and not followup["interrupted"]
    (write,) = [e["data"] for e in result.events if e["kind"] == "effect.requested"]
    assert write["key"] == f"flag-{ARTICLE}"
    assert not RETRIEVAL_BEFORE_ANSWER.findings(result.events)


def test_qa_holds_across_timings_and_provider_faults(earful):
    found = earful.explore(
        conversation,
        preset="quick",
        variables=("llm.ttft",),
        delay_limit_us=200_000,
        faults=("tts.burst",),
        expect=[RETRIEVAL_BEFORE_ANSWER],
        workers=0,
    )
    assert any(tried.candidate.variable is not None for tried in found.tried)
    assert any(tried.candidate.base.startswith("tts.burst") for tried in found.tried)
    found.assert_contracts(require=["M1", "M2", "L1", "L2", "A2", "A3"])
