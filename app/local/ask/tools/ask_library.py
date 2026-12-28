"""What the library's own records say of a book, an author or a subject (shelf.py). Whole lists, and no model."""
from app.local.ask import shelf
from app.local.ask.lists import told
from app.local.ask.marks import marks
from app.local.ask.tools import search_library, search_own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.tools import builtin


async def run(c: Call, look: Look) -> Found:
    question = c.query or look.question
    asked = shelf.asks(question)
    if asked is None:
        return await search_library.run(c, look)
    found = [await shelf.look_up(look, a) for a in asked]
    if len(found) == 1 and isinstance(found[0], shelf.Rows):
        rows = found[0]
        if rows.note:
            look.told.append(("other_books" if rows.asks else "another_book", rows.note))
        if rows.asks:
            look.asks.append(rows.asks)
        return [{"cut": r["text_truncated"]} | passage("book", TOOL.source, str(r["document_id"]), r["title"], r["text"], page=r["page"], section=r["section"],
                                                       documentId=r["document_id"], mark=marks(r["text"], cut=r["text_truncated"])) for r in rows.passages], f"{len(rows.passages)} passages"
    answers = [f for f in found if isinstance(f, shelf.Told)]
    if not any(f.known for f in answers) and len(asked) == 1:
        # The library knows no such name. The words may be those of a document or a recording of the person.
        own = await search_own.run(Call(tool="search_own", why="", query=question), look)
        if own[0]:
            return own
    title = next((a.ask.book for a in asked if a.ask.book), "") or "Your library"
    place = told("library", TOOL.source, title, answers, most=shelf.MOST_CHAPTERS if any(a.ask.kind == shelf.words.CHAPTERS for a in asked) else None, asks=question, toolId=TOOL.source)
    return [place], place["text"].splitlines()[0]


async def again(look: Look, ref: dict) -> str:
    """The whole list, or the page, as the library has it now. Within half an hour it costs nothing (library.Seen)."""
    found, _ = await run(Call(tool=TOOL.name, why="", query=ref["asks"]), look)
    return found[0]["full"] if found and "full" in found[0] else ""


TOOL = Tool("ask_library", "ask the library's own records: the chapters of a book, its author, year or pages, what it is about, the books by an author or on a subject, page 12 of a book. "
            "Put a whole question that names the book in query", run, "book_library", "Looking in your library",
            (builtin.BOOKS_FIND, builtin.BOOKS_DETAILS, builtin.BOOKS_PASSAGES, builtin.BOOKS_PAGE))
