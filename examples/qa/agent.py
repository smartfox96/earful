"""A LiveKit assistant that answers product questions and flags outdated documentation."""

import livekit.agents as lk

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


class DocsAgent(lk.Agent):
    def __init__(self) -> None:
        super().__init__(instructions="Answer from the product docs. Flag an article if asked.")
        self._docs = Documentation()
        self._tickets = Tickets()

    @lk.function_tool
    async def search_docs(self, topic: str) -> dict[str, str]:
        """Find an article and its answer by topic."""
        return await self._docs.search(topic)

    @lk.function_tool
    async def flag_outdated_doc(self, article_id: str) -> str:
        """File a review ticket for the given article."""
        if article_id != ARTICLE:
            raise ValueError(f"Unknown article {article_id!r}")
        receipt = await self._tickets.file(article_id, idempotency_key=f"flag-{article_id}")
        return f"Review ticket {receipt} filed."
