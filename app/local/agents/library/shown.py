"""The same answers for a screen, as cards (app/local/cards.py). Every value is a field of what the library returned; nothing is
read out of a sentence. Whoever sends a card asks the gate about its words (app/local/agents/delivery.py). Pure.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from app.local import cards
from app.local.agents.library import lines
from app.local.agents.library.titles import Book

SOURCE_CHARS = 700              # of a passage that an answer was written from
MOST_BOOKS = 30
Fact = Literal["authors", "year", "pages"]


def _book(book: Book) -> cards.Book:
    return cards.Book(title=book["title"], authors=list(book["authors"]), year=book["year"], pages=book["page_count"])


def books(found: Sequence[Book], *, asked: Fact | None = None, closest: bool = False, more: bool = False, note: str = "") -> cards.Books:
    return cards.Books(items=[_book(b) for b in found[:MOST_BOOKS]], asked=asked, closest=closest, more=more or len(found) > MOST_BOOKS, note=note or None)


def outline(document: Book, *, more: bool, note: str) -> cards.Outline:
    return cards.Outline(title=document["title"], more=more, note=note or None,
                         items=[cards.OutlineItem(title=c["title"], page=c["page"]) for c in lines.chapters_of(document)])


def pages(title: str, texts: Sequence[tuple[int, str]], note: str) -> cards.Passages:
    return cards.Passages(items=[cards.Passage(title=title, page=page, text=text) for page, text in texts], note=note or None)


def passages(rows: Sequence[dict], clean: lines.Clean, *, answer: str = "", more: bool = False, note: str = "") -> cards.Passages:
    """`rows` are the passages that an answer rests on, or the one that comes closest."""
    return cards.Passages(answer=answer or None, more=more, note=note or None, items=[
        cards.Passage(title=r["title"], section=r["section"] or None, page=r["page"], text=lines.cut(clean(lines.flat(r["text"]))[0], SOURCE_CHARS)[0])
        for r in rows[:5]])


def summary(title: str, text: str, *, answer: str = "", note: str = "") -> cards.Passages:
    """The library's own summary of a book, which has no page."""
    return cards.Passages(answer=answer or None, note=note or None, items=[cards.Passage(title=title, text=lines.cut(text, cards.TEXT_CHARS)[0])])


NOTHING = cards.Books(items=[])
