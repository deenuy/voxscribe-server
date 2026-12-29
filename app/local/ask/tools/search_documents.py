"""Documents and other sources the person added: pages, files, notes. The engine's own index, by words and by meaning."""
import asyncio

from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.pg_index import PostgresKnowledgeIndex
from app.local.usage.features import doing

# The sources of a project: what was added to it, and for a folder the files in it.
_HERE = "SELECT s.id FROM project_sources f JOIN sources s ON s.id = f.source_id OR s.parent_id = f.source_id WHERE f.project_id = %s"


async def run(c: Call, look: Look) -> Found:
    here = None
    if look.inside:
        here = [key for (key,) in await own.rows(look, _HERE, (look.inside,))]
        if not here:
            return [], "0 passages"
    found = await passages(c.query or look.question, look, here)
    return found, f"{len(found)} passages"


async def passages(query: str, look: Look, here: list[str] | None) -> list[dict]:
    """What fits the words, in the sources `here` or, with None, in all of them."""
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
    hits = await index.search(vector, own.any_word(query), k=look.limit * 2, source_ids=here)
    names = await index.source_names({h.source_id for h in hits})
    found = [passage("document", "documents", h.source_id, names.get(h.source_id, "Untitled"), h.text[:1600], locator=h.locator,
                     sourceId=h.source_id, chunkId=h.chunk_id) for h in hits]
    return [p for p in found if own.fits(query, f"{p['title']} {p['text']}")][:look.limit]


TOOL = Tool("search_documents", "find passages in the documents and other sources the person added to VoxScribe", run, "documents", "Searching your documents")
