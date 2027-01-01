"""The person's own library, served by Bookhound on the engine's machine (docs/tools/book_library.md)."""
from __future__ import annotations

from app.local.connectors import executor
from app.local.counting import form
from app.local.tool_pages.contracts import (
    Connection,
    Example,
    Health,
    Part,
    Profile,
    Row,
    Setting,
    Step,
    Verified,
    health_of,
    used,
)
from app.local.tool_pages.online import host
from app.local.tools import builtin as b
from app.local.tools.runtime import CallContext, ToolOutcome


def _connection(app) -> Connection:
    return Connection("mcp", "http", "Bookhound", host(getattr(app.state.settings, "bookhound_url", "")), "Your own books", "somebody_else")


async def _settings(app) -> list[Setting]:
    return [Setting("Address", host(app.state.settings.bookhound_url), "VOXSCRIBE_BOOKHOUND_URL")]


async def _health(app, row: Row) -> Health:
    seen = health_of(row)
    held, changed = await executor.held_back(app, executor.connector_of(b.BOOKS_FIND))
    if not held:
        return Health([*seen.parts, Part("Tools", "approved")] if row["state"] == "ready" else seen.parts)
    if not changed:
        return Health([*seen.parts, Part("Tools", "not_available")], blocked=held)
    n = len(changed)
    return Health([*seen.parts, Part("Tools", "changed")], Step(
        "Approve change", "A tool of your library changed" if n == 1 else f"{n} tools of your library changed",
        "Vox holds each tool to the version that was approved. Bookhound now describes "
        f"{'one of them' if n == 1 else 'some of them'} in other words, so {'it is' if n == 1 else 'they are'} not used until you have "
        "looked at the change. The others go on working.", review=True), held)


def _found(out: ToolOutcome) -> str:
    n = out.result["result_count"]
    return f"{n} {form(n, 'book')} found"


async def _search(app) -> list[Verified]:
    call = executor.run(app, b.BOOKS_FIND, {"query": "introduction", "limit": 3}, CallContext(session_id=None, turn_id=None))
    return [await used("Book library", call, _found)]


PROFILES = (
    Profile("book_library", {b.BOOKS_FIND: "Find a book", b.BOOKS_DETAILS: "Read what a book is about",
                             b.BOOKS_PASSAGES: "Find a passage", b.BOOKS_PAGE: "Read a page"},
            "Vox can't change or add a book. What it reads is not kept.",
            (Example("Who wrote AI-Powered Search?", uses=b.BOOKS_FIND, icon="person"),
             Example("Find books about leadership", uses=b.BOOKS_FIND, icon="books"),
             Example("What do my books say about learning to rank?", uses=b.BOOKS_PASSAGES, icon="page"),
             Example("What chapters does AI-Powered Search have?", uses=b.BOOKS_DETAILS, icon="list"),
             Example("Read page 28 of AI-Powered Search", uses=b.BOOKS_PAGE, icon="page")), connection=_connection, settings=_settings,
            health=_health, verify=_search, asks="Whether there is a book about \"introduction\", and only how many",
            placeholder="Ask about your books..."),
)
