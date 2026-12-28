"""Web search: the executor behind the `web.search` record (app/local/tools/builtin.py), run through the
tool runtime on the delegate lane. Two providers, chosen by the operator in VOXSCRIBE_SEARCH_PROVIDER:

  firecrawl   Firecrawl's hosted MCP server, app/local/tools/firecrawl.py. No key and no account. The search
              words go to Firecrawl
  searxng     (when unset) a SearXNG instance that the operator runs: VOX_SEARXNG_URL, by default
              http://127.0.0.1:8080. The search words go from there to its search engines

Each gives a title, an excerpt and an address per result. The result is untrusted text. Whoever puts it in
front of a model wraps it first (app/local/turns/untrusted.py); this module adds no boundary of its own.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Sequence

from app.local import cards
from app.local.tools import builtin

log = logging.getLogger("app.local.tools.web_search")

_SEARXNG_URL = os.environ.get("VOX_SEARXNG_URL", "http://127.0.0.1:8080")
_TOP_N       = 5
_TIMEOUT_S   = 6.0
EXCERPT_CHARS = 240              # of a page, on a card

# The HTTP transport: None is httpx's own. Tests put a fake here to count what would be sent.
TRANSPORT = None


class Results(str):
    """The results as text, one line each, and `rows`: the same as (title, address, excerpt), for whoever shows them."""

    rows: tuple[tuple[str, str, str], ...]

    def __new__(cls, rows: Iterable[tuple[str, str, str]]) -> Results:
        rows = tuple(rows)
        made = super().__new__(cls, "\n".join(f"{n}. {title}: {text} ({url})" for n, (title, url, text) in enumerate(rows, 1)))
        made.rows = rows
        return made


def card(items: Sequence[tuple[str, str, str]], *, answer: str = "", note: str = "") -> cards.Links:
    """The pages that were found, those with an address that can be opened (cards.link)."""
    found = [link for title, url, text in items if (link := cards.link(title, url, text[:EXCERPT_CHARS])) is not None]
    return cards.Links(items=found[:_TOP_N], answer=answer or None, note=note or None)


async def _call(arguments: dict) -> str:
    import httpx
    query = (arguments.get("query") or "").strip()
    if not query:
        return "[web_search: empty query]"

    searxng_url = os.environ.get("VOX_SEARXNG_URL", _SEARXNG_URL)
    url = f"{searxng_url}/search"
    params = {"q": query, "format": "json", "language": "en"}

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S, transport=TRANSPORT) as client:
            r = await client.get(url, params=params)
            r.raise_for_status()
            data = r.json()
    except Exception as exc:
        # The exception's text can carry the request URL, and so the query: log its type only.
        log.warning("web_search: SearXNG request failed: %s", type(exc).__name__)
        return f"[web_search: unavailable: {type(exc).__name__}]"

    results = data.get("results", [])[:_TOP_N]
    if not results:
        return "[web_search: no results]"

    # A concise list, one line per result: the reply model writes the answer from it.
    return Results(tuple(" ".join(str(r.get(key) or "").split()) for key in ("title", "url", "content")) for r in results)


def provider() -> str:
    return os.environ.get("VOXSCRIBE_SEARCH_PROVIDER", "").strip().lower() or "searxng"


def address() -> str:
    return os.environ.get("VOX_SEARXNG_URL", _SEARXNG_URL)


def sends() -> str:
    """What the person is told about what leaves the machine: it depends on the provider."""
    return ("The words you ask to look up, to Firecrawl" if provider() == "firecrawl"
            else builtin.TOOLS["web"].sends)


async def search(query: str) -> str:
    """The results as text, one line each, or a line in square brackets that says why there are none."""
    if provider() == "firecrawl":
        from app.local.tools import firecrawl

        return await firecrawl.search(query, limit=_TOP_N)
    return await _call({"query": query})


TOO_MANY_LINE = "I've looked up as much as I may for now. Try again a little later."
_RESULT_MAX_CHARS = 20_000       # the web.search record's result bound


def _count_results(search_result: str) -> int:
    return len([ln for ln in search_result.splitlines()
                if ln.startswith("1.") or ln[:2] in ("2.", "3.", "4.", "5.")])


async def execute(args: dict):
    """The web.search executor, run by the tool runtime. SearXNG unreachable is a failure."""
    from app.local.tools.runtime import ToolFailed, ToolResult  # lazy: no import cycle

    text = await search(args["query"])        # the module's name, so a test can replace it
    if text.startswith("[web_search: too many"):
        raise ToolFailed("too_many_calls", TOO_MANY_LINE)
    if text.startswith("[web_search: unavailable"):
        raise ToolFailed("unavailable")
    return ToolResult(fields={"text": text[:_RESULT_MAX_CHARS], "result_count": _count_results(text)},
                      items=getattr(text, "rows", ()))


async def is_reachable() -> bool:
    """Does the provider answer? It is asked without a search: SearXNG at /healthz, Firecrawl for its tools."""
    if provider() == "firecrawl":
        from app.local.tools import firecrawl

        return await firecrawl.is_reachable()
    import httpx
    searxng_url = os.environ.get("VOX_SEARXNG_URL", _SEARXNG_URL)
    try:
        async with httpx.AsyncClient(timeout=1.0) as client:
            r = await client.get(f"{searxng_url}/healthz")
            return r.status_code == 200
    except Exception:
        return False
