"""Documents and other sources the person added: pages, files, notes. The engine's own index, by words and by meaning."""
import asyncio

from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.pg_index import PostgresKnowledgeIndex
from app.local.usage.features import doing


async def run(c: Call, look: Look) -> Found:
    query = c.query or look.question
    index = PostgresKnowledgeIndex(look.pool)

    def embed() -> list[float]:
        with doing("ask"):
            return look.app.state.providers["embedding_provider"].embed([query])[0]
    try:
        async with asyncio.timeout(10):
            vector = await asyncio.to_thread(embed)
    except Exception:  # noqa: BLE001 - words find what a vector would have
        vector = []
    # By any of the words first: a whole question seldom stands in one place.
    hits = await index.search(vector, own.any_word(query), k=look.limit * 2)
    names = await index.source_names({h.source_id for h in hits})
    found = [passage("document", TOOL.source, h.source_id, names.get(h.source_id, "Untitled"), h.text[:1600], locator=h.locator,
                     sourceId=h.source_id, chunkId=h.chunk_id) for h in hits]
    found = [p for p in found if own.fits(query, f"{p['title']} {p['text']}")][:look.limit]
    return found, f"{len(found)} passages"


TOOL = Tool("search_documents", "find passages in the documents and other sources the person added to VoxScribe", run, "documents", "Searching your documents")
