"""Web search by Firecrawl's hosted MCP server (https://github.com/firecrawl/firecrawl-mcp-server, MIT).

Without a key it offers search, within a daily limit for each network address. The engine uses that one tool.

What leaves the machine: the search words, how many results are wanted, and one fixed sentence that the
server asks for ("objective"). No account, no key, nothing about the person or the device. Firecrawl sees
the network address. How long it keeps the words is not stated where we looked.

The server changes often, so its definition cannot be held to a digest like those of our own servers
(connectors/catalog.py). It is held to a contract: the tool is there, it takes what we send, and it
needs nothing that we do not. No model here ever sees its description, so changed words can mislead nobody.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

from app.local.observability import trace as traces

log = logging.getLogger("app.local.tools.firecrawl")

ADDRESS = "https://mcp.firecrawl.dev/v2/mcp"
TOOL = "firecrawl_search"
OBJECTIVE = "Find the current facts that answer the query."
SNIPPET_CHARS = 1_500
_KNOWN_S, _DOWN_S = 3600.0, 60.0

_seen: tuple[bool, float] | None = None        # (does it meet the contract, when we looked)


def meets_contract(listed: Mapping[str, Mapping[str, Any]]) -> bool:
    schema = (listed.get(TOOL) or {}).get("inputSchema") or {}
    takes, sent = schema.get("properties") or {}, {"query": "string", "objective": "string", "limit": None}
    return (set(schema.get("required") or ()) <= set(sent)
            and all(name in takes and kind in (None, takes[name].get("type")) for name, kind in sent.items()))


def _known() -> bool | None:
    if _seen is None or time.monotonic() - _seen[1] > (_KNOWN_S if _seen[0] else _DOWN_S):
        return None
    return _seen[0]


async def _visit(session) -> bool:
    global _seen
    if (known := _known()) is None:
        known = meets_contract(await session.list_tools())
        _seen = (known, time.monotonic())
        if not known:
            log.warning("firecrawl: its search tool is missing or takes something else now")
    return known


async def is_reachable() -> bool:
    global _seen
    if (known := _known()) is not None:
        return known
    try:
        from app.local.connectors.client import open_hosted

        async with open_hosted(ADDRESS) as session:
            return await _visit(session)
    except Exception as exc:  # noqa: BLE001 - whatever it is, it does not answer
        log.warning("firecrawl: not reachable error=%s", type(exc).__name__)
        _seen = (False, time.monotonic())
        return False


async def search(query: str, *, limit: int) -> str:
    """As web_search.search(). The log names a kind of error and never the words."""
    query = " ".join(query.split())
    if not query:
        return "[web_search: empty query]"
    began, how = traces.now_ms(), "ok"
    try:
        from app.local.connectors.client import open_hosted

        async with open_hosted(ADDRESS) as session:
            if not await _visit(session):
                how = "contract"
                return "[web_search: unavailable: contract]"
            failed, _structured, text = await session.call(TOOL, {"query": query, "limit": limit, "objective": OBJECTIVE})
    except Exception as exc:  # noqa: BLE001
        problem = getattr(getattr(exc, "process", None), "problem", None) or type(exc).__name__
        how = problem.lower()
        log.warning("firecrawl: search failed: %s", problem)
        return "[web_search: too many calls]" if problem == "too_many_calls" else f"[web_search: unavailable: {problem}]"
    finally:
        if (trace := traces.current()) is not None:
            trace.add("connector", name="firecrawl", since_ms=began, status=how, connector="firecrawl", tool="web.search")
    if failed:
        busy = re.search(r"rate.?limit|too many|credits|\b429\b|quota", text, re.IGNORECASE)
        log.warning("firecrawl: search refused busy=%s", bool(busy))
        return "[web_search: too many calls]" if busy else "[web_search: unavailable: refused]"
    return as_lines(text, limit)


def as_lines(answer: str, limit: int) -> str:
    try:
        found = json.loads(answer)["data"]["web"]
        rows = [(r["url"], r.get("title") or "", r.get("description") or "") for r in found if isinstance(r.get("url"), str)]
    except (ValueError, KeyError, TypeError, AttributeError):
        return "[web_search: unavailable: bad_answer]"
    from app.local.tools.web_search import Results  # here: that module imports this one

    return Results((_plain(title)[:200], url, _plain(text)[:SNIPPET_CHARS]) for url, title, text in rows[:limit]) or "[web_search: no results]"


def _plain(markdown: str) -> str:
    """The words of a page's excerpt, without its links, pictures, tables' lines and marks."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", str(markdown))
    text = re.sub(r"\\?\[\\?\[?(?:\d+|edit)\\?\]?\\?\](?:\([^)]*\))?", " ", text)       # footnotes
    text = re.sub(r"\[([^\]]*)\]\((?:[^()]|\([^)]*\))*\)", r"\1", text)
    text = re.sub(r"\|[-:| ]+\|", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    return " ".join(re.sub(r"[#*_`|>\\]+", " ", text).split())
