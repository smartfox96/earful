"""A Pipecat assistant that answers product questions and flags outdated documentation."""

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import FunctionCallParams, LLMService

ARTICLE = "key-rotation"
ANSWER = (
    "Create a second key and deploy it to every client before you revoke the first one. "
    "Both keys stay valid during the seven-day grace period. "
    "Check the audit log for clients still using the old key before you revoke it."
)


class Documentation:
    async def search(self, topic: str) -> dict[str, str]:
        if "rotation" in topic.casefold():
            return {"article_id": ARTICLE, "answer": ANSWER}
        return {"answer": "No article matched that topic."}


class Tickets:
    def __init__(self) -> None:
        self._tickets: dict[str, str] = {}

    async def file(self, article_id: str, *, idempotency_key: str) -> str:
        return self._tickets.setdefault(idempotency_key, f"DOC-{len(self._tickets) + 1}")


def docs_bot(llm: LLMService) -> LLMContext:
    docs, tickets = Documentation(), Tickets()

    async def search_docs(params: FunctionCallParams) -> None:
        await params.result_callback(await docs.search(params.arguments["topic"]))

    async def flag_outdated_doc(params: FunctionCallParams) -> None:
        article_id = params.arguments["article_id"]
        if article_id != ARTICLE:
            raise ValueError(f"Unknown article {article_id!r}")
        receipt = await tickets.file(article_id, idempotency_key=f"flag-{article_id}")
        await params.result_callback(f"Review ticket {receipt} filed.")

    llm.register_function("search_docs", search_docs)
    llm.register_function("flag_outdated_doc", flag_outdated_doc)
    return LLMContext(
        messages=[
            {"role": "system", "content": "Answer from the product docs. Flag an article if asked."}
        ],
        tools=[
            FunctionSchema(
                "search_docs",
                "Find an article and its answer by topic.",
                {"topic": {"type": "string"}},
                ["topic"],
            ),
            FunctionSchema(
                "flag_outdated_doc",
                "File a review ticket for the given article.",
                {"article_id": {"type": "string"}},
                ["article_id"],
            ),
        ],
    )
