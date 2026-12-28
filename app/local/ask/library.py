"""The book library, read through its connector's four tools and never in another way.

The connector gives a key 30 calls a minute and 100,000 characters of text in 24 hours. A search of six passages is up
to 7,200, so what was read is spent well:

    seen again       a search or a page asked for once in a conversation comes from memory. Nothing of a book is stored
    small steps      a search asks for four passages, and one question reads QUESTION_MOST at most
    thrift           past THRIFTY_FROM a search asks for two, and near the end for as many as still fit: a reply that
                     would go over the day's text is refused whole, after the search has run
    pages            whole pages are read for a plan only while there is plenty, and for a check while any fit
    told, not tried  once the service says that the day's text is used up, it is not asked again (connectors/services.py)

The count is of what Ask read. Others use the same key, and the service forgets its own count when it starts again, so
its word decides and this one only makes Ask careful.
"""
from __future__ import annotations

import json
import time
from collections import OrderedDict

from app.local import tenancy
from app.local.ask.offline import terms
from app.local.ask.tools.base import Look, Unavailable, through_the_runtime
from app.local.tools import builtin

DAY_LIMIT = 100_000
THRIFTY_FROM = 60_000
SEARCH_PASSAGES, THRIFTY_PASSAGES = 4, 2
CHECK_PAGES = 2             # that a check of one answer may read
QUESTION_MOST, PASSAGE_MOST, PAGE_MOST = 20_000, 1_200, 4_000
KEEP_S, KEEP_MOST = 30 * 60, 300


class Seen:
    """What was read lately, for each conversation of each person. In memory only."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._kept: OrderedDict[tuple, tuple[float, int, dict]] = OrderedDict()

    def get(self, key: tuple, limit: int) -> dict | None:
        at, asked, answer = self._kept.get(self._mine(key), (0.0, 0, {}))
        return answer if answer and asked >= limit and self._clock() - at < KEEP_S else None

    def put(self, key: tuple, limit: int, answer: dict) -> None:
        self._kept[self._mine(key)] = (self._clock(), limit, answer)
        for old in [k for k, (at, _, _) in self._kept.items() if self._clock() - at >= KEEP_S]:
            del self._kept[old]
        while len(self._kept) > KEEP_MOST:
            self._kept.popitem(last=False)

    def forget(self, tenant: str | None) -> None:
        for key in [k for k in self._kept if k[0] == tenant]:
            del self._kept[key]

    @staticmethod
    def _mine(key: tuple) -> tuple:
        return tenancy.current_tenant(), *key


def seen(app) -> Seen:
    found = getattr(app.state, "ask_seen", None)
    if found is None:
        found = app.state.ask_seen = Seen()
    return found


async def used(pool) -> int:
    """Characters of book text that Ask read in the last 24 hours."""
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT coalesce(sum(chars), 0) FROM ask_library_reads WHERE at > now() - interval '24 hours'")).fetchone()
    return int(row[0])


async def _spent(pool, chars: int) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM ask_library_reads WHERE at < now() - interval '2 days'")
        await conn.execute("INSERT INTO ask_library_reads (chars) VALUES (%s)", (chars,))
        await conn.commit()


async def _read(look: Look, name: str, args: dict, key: tuple, limit: int = 1) -> dict:
    kept, key = seen(look.app), (look.thread, name, *key)
    if (known := kept.get(key, limit)) is not None:
        return known
    outcome = await through_the_runtime(look, name, args)
    answer = json.loads(outcome.result["text"])
    chars = (sum(len(p["text"]) for p in [*answer.get("passages", ()), *answer.get("pages", ())]) + len(answer.get("summary", "")))
    if chars:
        look.spent["books"] += chars
        await _spent(look.pool, chars)
    kept.put(key, limit, answer)
    return answer


async def thrifty(look: Look) -> bool:
    return await used(look.pool) >= THRIFTY_FROM


async def spares_pages(look: Look, count: int) -> bool:
    """Whether whole pages may be read: they are the dearest."""
    return look.spent["books"] + count * PAGE_MOST <= QUESTION_MOST and not await thrifty(look)


async def page_for_check(look: Look, document_id: int, page: int) -> str | None:
    """The page a doubted sentence cites, when the search gave only a part of the passage. None: it could not be read."""
    if look.spent["checks"] >= CHECK_PAGES or await used(look.pool) + PAGE_MOST > DAY_LIMIT:
        return None
    look.spent["checks"] += 1
    try:
        return (await pages(look, document_id, page, page))["pages"][0]["text"]
    except (Unavailable, IndexError):
        return None


async def passages(look: Look, query: str, limit: int) -> list[dict]:
    limit = await _affords(look, min(limit, SEARCH_PASSAGES))
    if limit < 1:
        return []
    query = " ".join(query.split())[:300]
    found = await _read(look, builtin.BOOKS_PASSAGES, {"query": query, "limit": limit}, tuple(sorted(set(terms(query)))) or (query,), limit)
    return found["passages"][:limit]


async def _affords(look: Look, limit: int) -> int:
    spent = await used(look.pool)
    if spent >= THRIFTY_FROM:
        # Never none: the service may have begun its count again, and only it knows.
        limit = min(limit, THRIFTY_PASSAGES, max(1, (DAY_LIMIT - spent) // PASSAGE_MOST))
    return min(limit, (QUESTION_MOST - look.spent["books"]) // PASSAGE_MOST)


INSIDE_ONE = 6              # passages, when one book is asked about: the library cannot search in one, so some are of others


async def call(look: Look, tool: str, args: dict) -> dict:
    """One call that the librarian's rules chose (shelf.py), within the day's text like any other of Ask."""
    if tool == builtin.BOOKS_PASSAGES:
        args = args | {"limit": max(1, await _affords(look, min(args["limit"], INSIDE_ONE)))}
    return await _read(look, tool, args, tuple(f"{k}={v}" for k, v in sorted(args.items())))


async def books(look: Look, query: str, limit: int) -> list[dict]:
    """Whole books by title, author or subject. It costs none of the day's text."""
    query = " ".join(query.split())[:300]
    found = await _read(look, builtin.BOOKS_FIND, {"query": query, "limit": limit}, tuple(sorted(set(terms(query)))) or (query,), limit)
    return found["documents"][:limit]


async def details(look: Look, document_id: int) -> dict:
    return await _read(look, builtin.BOOKS_DETAILS, {"document_id": document_id}, (document_id,))


async def pages(look: Look, document_id: int, start: int, end: int) -> dict:
    return await _read(look, builtin.BOOKS_PAGE, {"document_id": document_id, "start_page": start, "end_page": end}, (document_id, start, end))
