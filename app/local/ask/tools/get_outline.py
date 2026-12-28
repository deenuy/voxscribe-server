"""The chapters of one book. It returns notes, not evidence. Copied from Bookhound (Apache License 2.0, see app/local/ask/__init__.py); here it goes through the connector."""
from app.local.ask import library
from app.local.ask.tools.base import Call, Found, Look, Tool
from app.local.tools import builtin


async def run(c: Call, look: Look) -> Found:
    if not c.document_id:
        return [], "document_id is needed. Find the book first"
    d = await library.details(look, c.document_id)
    return [], "\n".join(f"p{o['page']} {o['title']}" for o in d["chapters"][:60]) or "No outline"


TOOL = Tool("get_outline", "see the chapters of one book with page numbers", run, "book_library", "Looking at the chapters",
            (builtin.BOOKS_DETAILS,), alone=True)
