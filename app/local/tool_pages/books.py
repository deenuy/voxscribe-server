"""The person's own library, served by Bookhound on the engine's machine."""
from __future__ import annotations

from app.local.tool_pages.contracts import Connection, Example, Profile, Setting
from app.local.tool_pages.online import host
from app.local.tools import builtin as b


def _connection(app) -> Connection:
    return Connection("mcp", "http", "Bookhound", host(getattr(app.state.settings, "bookhound_url", "")), "Your own books", "somebody_else")


async def _settings(app) -> list[Setting]:
    return [Setting("Address", host(app.state.settings.bookhound_url), "VOXSCRIBE_BOOKHOUND_URL")]


PROFILES = (
    Profile("book_library", {b.BOOKS_FIND: "Find a book", b.BOOKS_DETAILS: "Read what a book is about",
                             b.BOOKS_PASSAGES: "Find a passage", b.BOOKS_PAGE: "Read a page"},
            "Vox can't change or add a book. What it reads is not kept.",
            (Example("Find a book about leadership in my library"),), connection=_connection, settings=_settings),
)
