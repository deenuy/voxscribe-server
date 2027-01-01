"""searxNcrawl (https://github.com/DasDigitaleMomentum/searxNcrawl, MIT) on the engine's own machine: an MCP server that searches through
the SearXNG beside it and reads pages with a browser of its own, so also those that are built by scripts.

It is one of two parts. When it does not answer, web_search.py asks SearXNG itself, and ask/web.py goes on with the pages that it could
read without a browser. Two of its tools are used, `search` and `crawl`. No sign-in and no site crawl is asked of it, though it offers both.

It has no protection against addresses inside this home. Its network is closed for them where it runs (the `guard` of its compose file), and
every address is checked here before it is handed over, as for our own reader.

It is held to a contract and not to a digest: the tools are there and take what is sent. No model ever sees its descriptions.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from app.local.egress import gate
from app.local.egress.words import address as address_of
from app.local.egress.words import sent
from app.local.observability import trace as traces

log = logging.getLogger("app.local.tools.searxncrawl")

SEARCH, CRAWL = "search", "crawl"
SENT = {SEARCH: {"query": "string", "max_results": "integer"}, CRAWL: {"urls": "array", "output_format": "string", "timeout": "integer", "concurrency": "integer", "remove_links": "boolean"}}
SNIPPET_CHARS, PAGE_S, MOST_BYTES = 1_500, 10, 4 * 1024 * 1024
AT_ONCE, READ_S = 2, 16.0      # pages at the same moment (with three all of them failed, measured on the Mac mini), and for one call in all
_KNOWN_S, _DOWN_S = 3600.0, 60.0

_one_call = asyncio.Lock()             # its browser reads for one question at a time
_seen: tuple[bool, float] | None = None        # (does it meet the contract, when we looked)


def address() -> str:
    return os.environ.get("VOXSCRIBE_CRAWLER_URL", "").strip() or "http://127.0.0.1:9555/mcp"


def meets_contract(listed: Mapping[str, Mapping[str, Any]]) -> bool:
    def takes(tool: str) -> bool:
        schema = (listed.get(tool) or {}).get("inputSchema") or {}
        given = schema.get("properties") or {}
        return set(schema.get("required") or ()) <= set(SENT[tool]) and all(name in given and kind == given[name].get("type", kind) for name, kind in SENT[tool].items())
    return takes(SEARCH) and takes(CRAWL)


def _known() -> bool | None:
    if _seen is None or time.monotonic() - _seen[1] > (_KNOWN_S if _seen[0] else _DOWN_S):
        return None
    return _seen[0]


@asynccontextmanager
async def _goes_out(tool: str, arguments: dict) -> AsyncIterator[None]:
    """It runs here and asks the internet for us: the search words go to the search engines, and each page is asked for at its site."""
    async with AsyncExitStack() as out:
        if tool == SEARCH:
            await out.enter_async_context(gate.going_out(gate.WEB_SEARCH, to="public search engines", text=arguments["query"]))
        for url in arguments.get("urls", ()):
            await out.enter_async_context(gate.going_out(gate.PAGE, to=urlsplit(url).hostname or "", text=sent(url, b"", ""), at=address_of(url), method="GET"))
        yield


async def _call(tool: str, arguments: dict) -> str | None:
    """Its answer, or None: it is away, it changed, or it failed. The log names a kind of error and never the words."""
    global _seen
    if _known() is False:
        return None
    began, how = traces.now_ms(), "ok"
    try:
        from app.local.connectors.client import open_service

        async with open_service(address(), None, max_bytes=MOST_BYTES) as session:
            if _known() is None:
                fits = meets_contract(await session.list_tools())
                _seen = (fits, time.monotonic())
                if not fits:
                    how = "contract"
                    log.warning("searxncrawl: its tools are missing or take something else now")
                    return None
            async with _goes_out(tool, arguments):
                failed, _structured, text = await session.call(tool, arguments)
            how = "failed" if failed else how
            return None if failed else text
    except gate.NotRecorded as exc:             # nothing is wrong with it
        how = exc.code
        return None
    except Exception as exc:  # noqa: BLE001 - whatever it is, it does not answer
        how = getattr(getattr(exc, "process", None), "problem", None) or type(exc).__name__
        log.warning("searxncrawl: %s failed error=%s", tool, how)
        _seen = (False, time.monotonic())
        return None
    finally:
        if (trace := traces.current()) is not None:
            trace.add("connector", name="searxncrawl", since_ms=began, status=str(how).lower(), connector="searxncrawl", tool="web.search")


async def is_reachable() -> bool:
    if (known := _known()) is not None:
        return known
    global _seen
    try:
        from app.local.connectors.client import open_service

        async with open_service(address(), None) as session:
            _seen = (meets_contract(await session.list_tools()), time.monotonic())
    except Exception:  # noqa: BLE001
        _seen = (False, time.monotonic())
    return _seen[0]


async def search(query: str, limit: int) -> list[tuple[str, str, str]] | None:
    """(title, address, excerpt) of each result; None: ask SearXNG itself."""
    said = await _call(SEARCH, {"query": query, "max_results": limit})
    try:
        found = json.loads(said) if said else None
        if not isinstance(found, dict) or "error" in found or not isinstance(found.get("results"), list):
            return None
        return [(plain(r.get("title") or "")[:200], r["url"], plain(r.get("content") or "")[:SNIPPET_CHARS]) for r in found["results"] if isinstance(r, dict) and isinstance(r.get("url"), str)]
    except ValueError:
        return None


async def read(urls: Sequence[str]) -> dict[str, str]:
    """The text of each page it could read. The caller has checked the addresses."""
    if not urls:
        return {}
    try:
        async with asyncio.timeout(READ_S), _one_call:
            said = await _call(CRAWL, {"urls": list(urls), "output_format": "json", "timeout": PAGE_S, "concurrency": AT_ONCE, "remove_links": True})
    except TimeoutError:                # slow pages say nothing about the server: it is asked again for the next question
        log.info("searxncrawl: reading took too long pages=%d", len(urls))
        return {}
    try:
        pages = json.loads(said).get("documents", []) if said else []
    except (ValueError, AttributeError):
        return {}
    return {d["request_url"]: text for d in pages if isinstance(d, dict) and d.get("status") == "success" and (text := lines(d.get("markdown") or ""))}


def lines(markdown: str) -> str:
    """The words of a page, line by line, without the marks of its layout."""
    return "\n".join(line for x in markdown.splitlines() if (line := plain(x)))


def plain(markdown: str) -> str:
    """Words without links, pictures, tables' lines and marks."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", str(markdown))
    text = re.sub(r"\\?\[\\?\[?(?:\d+|edit)\\?\]?\\?\](?:\([^)]*\))?", " ", text)       # footnotes
    text = re.sub(r"\[([^\]]*)\]\((?:[^()]|\([^)]*\))*\)", r"\1", text)
    text = re.sub(r"\|[-:| ]+\|", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    return " ".join(re.sub(r"[#*_`|>\\]+", " ", text).split())
