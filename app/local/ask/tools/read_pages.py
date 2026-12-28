"""Full pages of one book. Copied from Bookhound (Apache License 2.0, see app/local/ask/__init__.py); here it goes through the connector.
Two pages at most, because a page is up to 4,000 characters of the day's text."""
from app.local.ask import library
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.tools import builtin

MOST_PAGES = 2


async def run(c: Call, look: Look) -> Found:
    if not c.document_id:
        return [], "document_id is needed. Find the book first"
    start = max(1, c.start_page or 1)
    end = min(max(start, c.end_page or start), start + min(MOST_PAGES, look.limit) - 1)
    if not await library.spares_pages(look, end - start + 1):
        return [], "not read: whole pages cost too much of the day's text now. Search for passages"
    found = await library.pages(look, c.document_id, start, end)
    return [passage("book", TOOL.source, str(found["document_id"]), found["title"], p["text"][:3500], page=p["page"], documentId=found["document_id"], mark=None)
            for p in found["pages"]], f"{len(found['pages'])} pages"


TOOL = Tool("read_pages", "read up to two full pages of one book. Use when a passage is cut off or needs its surroundings",
            run, "book_library", "Reading pages", (builtin.BOOKS_PAGE,))
