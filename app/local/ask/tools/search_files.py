"""The files that were added to this very question, before anything else (app/local/ask/files.py). Never offered to a planner's
choice: without such files the tool cannot be used, and with them code asks for it."""
from app.local.ask import files, own
from app.local.ask.tools import search_documents
from app.local.ask.tools.base import Call, Found, Look, Tool, passage

# So many places of each file, spread over it from its beginning to its end.
_SPREAD = """
    SELECT s.id, s.name, c.id, c.text, c.locator FROM unnest(%(files)s::text[]) WITH ORDINALITY f(id, n) JOIN sources s ON s.id = f.id
    JOIN source_chunks c ON c.source_id = s.id CROSS JOIN LATERAL (SELECT count(*) AS total FROM source_chunks WHERE source_id = s.id) t
    WHERE c.ordinal IN (SELECT DISTINCT (k * t.total / %(each)s)::int FROM generate_series(0, %(each)s - 1) k)
    ORDER BY f.n, c.ordinal"""


async def run(c: Call, look: Look) -> Found:
    """By words and meaning. A file in which nothing fits, or a question about the file itself, gives places from all over it."""
    found = [] if files.about_it(look.question) else await search_documents.passages(c.query or look.question, look, list(look.files))
    without = [f for f in look.files if all(p["ref"]["sourceId"] != f for p in found)]
    if without and (room := look.limit - len(found) if found else look.limit) > 0:
        rows = await own.rows(look, _SPREAD, {"files": without, "each": max(1, room // len(without))})
        found += [passage("document", "documents", key, name, text[:1600], locator=locator or "", sourceId=key, chunkId=chunk) for key, name, chunk, text, locator in rows]
    return found[:look.limit], f"{len(found[:look.limit])} passages in the files that were added"


TOOL = Tool("search_files", "the files that were added to this question", run, files.SOURCE, "Looking in what you added")
