"""Whole books by title, author or subject. It returns notes, not evidence. Copied from Bookhound (Apache License 2.0, see app/local/ask/__init__.py); here it goes through the connector."""
from app.local.ask import library
from app.local.ask.tools.base import Call, Found, Look, Tool
from app.local.tools import builtin


async def run(c: Call, look: Look) -> Found:
    docs = await library.books(look, c.query or look.question, 6)
    return [], "\n".join(f"document {d['document_id']}: {d['title']} by {', '.join(d['authors'][:3]) or 'unknown'} ({d['doc_type']}, {d['page_count']} pages)"[:300]
                         for d in docs) or "No documents"


TOOL = Tool("search_library", "find whole books by title, author or subject. Use when a specific work is named, or to pick a book to read",
            run, "book_library", "Looking for a book", (builtin.BOOKS_FIND,), alone=True)
