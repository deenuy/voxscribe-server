"""Web search: the executor behind the `web.search` record (app/local/tools/builtin.py), run through the tool runtime on the delegate lane.

    searxNcrawl   an MCP server beside the engine (searxncrawl.py), which asks
    SearXNG       a metasearch engine on the same machine: VOXSCRIBE_SEARXNG_URL, by default http://127.0.0.1:8080. When searxNcrawl does
                  not answer, SearXNG is asked directly. It asks the public search engines, which see the search words

Both are the operator's own. No key, no account and no company in between. Each gives a title, an excerpt and an address per result. The
result is untrusted text. Whoever puts it in front of a model wraps it first (app/local/turns/untrusted.py); this module adds no boundary of its own.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Sequence

from app.local import cards
from app.local.egress import gate
from app.local.tools import searxncrawl

log = logging.getLogger("app.local.tools.web_search")

_TOP_N       = 5                 # that are said, and shown on a card
MOST         = 10                # that are found. Ask reads more of them than are said
_TIMEOUT_S   = 6.0
EXCERPT_CHARS = 240              # of a page, on a card
SENT_TO = "public search engines"

# The HTTP transport: None is httpx's own. Tests put a fake here to count what would be sent.
TRANSPORT = None


class Results(str):
    """The first results as text, one line each, and `rows`: all of them as (title, address, excerpt), for whoever shows or reads them."""

    rows: tuple[tuple[str, str, str], ...]

    def __new__(cls, rows: Iterable[tuple[str, str, str]]) -> Results:
        rows = tuple(rows)
        made = super().__new__(cls, "\n".join(f"{n}. {title}: {text} ({url})" for n, (title, url, text) in enumerate(rows[:_TOP_N], 1)))
        made.rows = rows
        return made


def card(items: Sequence[tuple[str, str, str]], *, answer: str = "", note: str = "") -> cards.Links:
    """The pages that were found, those with an address that can be opened (cards.link)."""
    found = [link for title, url, text in items if (link := cards.link(title, url, text[:EXCERPT_CHARS])) is not None]
    return cards.Links(items=found[:_TOP_N], answer=answer or None, note=note or None)


def address() -> str:
    return os.environ.get("VOXSCRIBE_SEARXNG_URL", "").strip() or "http://127.0.0.1:8080"


async def _searxng(query: str) -> str:
    try:
        async with gate.client(gate.WEB_SEARCH, to=SENT_TO, timeout=_TIMEOUT_S, transport=TRANSPORT) as client:
            r = await client.get(f"{address()}/search", params={"q": query, "format": "json", "language": "en"})
            r.raise_for_status()
            data = r.json()
    except Exception as exc:
        # The exception's text can carry the request URL, and so the query: log its type only.
        log.warning("web_search: SearXNG request failed: %s", type(exc).__name__)
        return f"[web_search: unavailable: {type(exc).__name__}]"
    results = data.get("results", [])[:MOST]
    if not results:
        return "[web_search: no results]"
    # A concise list, one line per result: the reply model writes the answer from it.
    return Results(tuple(" ".join(str(r.get(key) or "").split()) for key in ("title", "url", "content")) for r in results)


async def search(query: str) -> str:
    """The results as text, one line each, or a line in square brackets that says why there are none."""
    query = " ".join((query or "").split())
    if not query:
        return "[web_search: empty query]"
    found = await searxncrawl.search(query, MOST)
    if found is None:
        return await _searxng(query)
    return Results(found[:MOST]) if found else "[web_search: no results]"


_RESULT_MAX_CHARS = 20_000       # the web.search record's result bound


def _count_results(search_result: str) -> int:
    return len([ln for ln in search_result.splitlines()
                if ln.startswith("1.") or ln[:2] in ("2.", "3.", "4.", "5.")])


async def execute(args: dict):
    """The web.search executor, run by the tool runtime. Neither of the two answering is a failure."""
    from app.local.tools.runtime import ToolFailed, ToolResult  # lazy: no import cycle

    text = await search(args["query"])        # the module's name, so a test can replace it
    if text.startswith("[web_search: unavailable"):
        raise ToolFailed(gate.NOT_RECORDED if gate.NotRecorded.__name__ in text else "unavailable")
    return ToolResult(fields={"text": text[:_RESULT_MAX_CHARS], "result_count": _count_results(text)},
                      items=getattr(text, "rows", ()))


async def searxng_answers() -> bool:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=1.0, transport=TRANSPORT) as client:
            return (await client.get(f"{address()}/healthz")).status_code == 200
    except Exception:  # noqa: BLE001
        return False


async def is_reachable() -> bool:
    """Whether anything can be looked up now. searxNcrawl asks SearXNG, so without SearXNG there is nothing. Asked without a search."""
    return await searxng_answers()
