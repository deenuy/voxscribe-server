"""Passages of the person's books by words and meaning. Copied from Bookhound (Apache License 2.0, see app/local/ask/__init__.py); here it goes through the connector."""
from app.local.ask import library
from app.local.ask.marks import marks
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.tools import builtin


async def run(c: Call, look: Look) -> Found:
    hits = await library.passages(look, c.query or look.question, look.limit)
    return [{"cut": p["text_truncated"]} | passage("book", TOOL.source, str(p["document_id"]), p["title"], p["text"], page=p["page"], section=p["section"],
                    documentId=p["document_id"], mark=marks(p["text"], cut=p["text_truncated"])) for p in hits], f"{len(hits)} passages"


TOOL = Tool("search_passages", "find passages in the person's books, papers and articles by words and meaning. Use several calls for several aspects",
            run, "book_library", "Searching your books", (builtin.BOOKS_PASSAGES,))
