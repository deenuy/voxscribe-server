"""What is said about books with no model: every word of it is the engine's or stands in what the library returned.

A sentence that is spoken comes first and is short; a list or a page goes on after it for a screen
(app/local/agents/delivery.py speaks the beginning). Pure.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.local.agents.library.titles import Book, plain, same_work

MAX_CHARS = 4_000               # as any answer of a run (replies.MAX_ANSWER_CHARS)
MAX_SUBJECT = 80
QUOTE_CHARS = 240
IN_ONE_SENTENCE = 4             # chapters

NO_SUCH_TITLE = "I didn't find a book with that title in your library. Ask me to search the web, and I'll look there."
NOTHING_FOUND = "I didn't find that in your library. Some of your books may not have been read yet."
NO_MORE = "That was all I found."
ASK_FOR_MORE = "There are more, so ask me for the next ones."
THREE_AT_MOST = "I read at most three pages at a time,"
NO_PROOF = "That doesn't prove anything, because I only see the pages that come closest."
LEFT_OUT = "I left some lines out, because they hold an address, a number, or something I may not say."

Clean = Callable[[str], tuple[str, bool]]      # a text without what may not be given, and whether something went

_FRONT = frozenset(("contents", "brief contents", "table of contents", "cover", "front cover", "back cover", "title page", "half title",
                    "copyright", "copyright page", "dedication", "index", "inside front cover", "inside back cover"))


def listed(items: Sequence[str]) -> str:
    return items[0] if len(items) == 1 else f"{items[0]} and {items[1]}" if len(items) == 2 else f"{', '.join(items[:-1])}, and {items[-1]}"


def about(subject: str) -> str:
    return subject if len(subject) <= MAX_SUBJECT else subject[:MAX_SUBJECT].rsplit(" ", 1)[0]


def writers(book: Book) -> str:
    names = list(book["authors"])
    return f"{names[0]} and others" if len(names) > 2 else listed(names) if names else ""


def dated(book: Book) -> str:
    return f"{book['title']} ({book['year']})" if book["year"] else book["title"]


def one(book: Book) -> str:
    """A book in a list: "Notes on Fog by Bo Mist (1999)"."""
    return " ".join(filter(None, [book["title"], f"by {writers(book)}" if book["authors"] else "", f"({book['year']})" if book["year"] else ""]))


def counted(books: Sequence[Book], *, or_more: bool = False) -> str:
    """ "3 books", "a paper", or "4 titles" when they are not all of one kind."""
    kinds = {b["doc_type"].lower() for b in books}
    kind = next(iter(kinds)) if len(kinds) == 1 and kinds <= {"book", "paper", "article", "report"} else "title"
    if len(books) == 1 and not or_more:
        return f"{'an' if kind == 'article' else 'a'} {kind}"
    n = f"at least {len(books)}" if or_more else str(len(books))
    return f"{n} {kind}{'' if len(books) == 1 else 's'}"


# ── one book ─────────────────────────────────────────────────────────────────


def author(book: Book) -> str:
    return f"{book['title']} is by {listed(book['authors'])}." if book["authors"] else f"Your library has {book['title']}, but names no author for it."


def year(book: Book) -> str:
    return f"{book['title']} is from {book['year']}." if book["year"] else f"Your library gives no year for {book['title']}."


def length(book: Book) -> str:
    return f"{book['title']} has {book['page_count']} pages."


def have(book: Book, *, yes: bool) -> str:
    known = [f"by {listed(book['authors'])}"] if book["authors"] else []
    known += [f"from {book['year']}"] if book["year"] else []
    known.append(f"with {book['page_count']} pages")
    return f"{'Yes, you' if yes else 'You'} have {', '.join([book['title'], *known])}."


def near(book: Book) -> str:
    return f"The closest title in your library is {book['title']}."


def also(editions: Sequence[Book], *, pages: bool = False) -> str:
    named = listed([dated(b) for b in editions[:3]])
    return (f"You also have another edition, {named}" if len(editions) == 1 else f"You also have other editions, {named}") + (
        ", where the pages may differ." if pages else ".")


def also_fits(others: Sequence[Book]) -> str:
    return f"{listed([b['title'] for b in others[:3]])} {'has' if len(others) == 1 else 'have'} those words in the title too."


# ── lists of books ───────────────────────────────────────────────────────────


def on(subject: str, sure: Sequence[Book], weak: Sequence[Book], *, yes: bool, more: bool, further: bool = False) -> str:
    subject = about(subject)
    if not sure:
        return (f"I found nothing {'more ' if further else ''}in your library that is clearly about {subject}."
                f" The closest {'is' if len(weak) == 1 else 'are'} {listed([one(b) for b in weak[:3]])}, which may be about something else.")
    begin = "You also have" if further else "Yes, you have" if yes else "You have"
    said = [f"{begin} {counted(sure)} on {subject}: {listed([one(b) for b in sure])}."]
    if pairs := editions(sure):
        said.append(pairs)
    return " ".join([*said, *([ASK_FOR_MORE] if more else [])])


def by(name: str, books: Sequence[Book], *, yes: bool, or_more: bool) -> str:
    if not books:
        return f"I found nothing in your library that names {name} as an author."
    said = [f"{'Yes, you' if yes else 'You'} have {counted(books, or_more=or_more)} by {name}: "
            f"{listed([dated(b) for b in books])}."]
    return " ".join([*said, *([pairs] if (pairs := editions(books)) else [])])


def editions(books: Sequence[Book]) -> str:
    """Said when a list holds one book twice: two editions are no two books."""
    for i, book in enumerate(books):
        if twins := [b for b in books[i + 1:] if same_work(book, b)]:
            return f"{'They' if len(twins) + 1 == len(books) else listed([b['title'] for b in (book, *twins)])} are editions of the same book."
    return ""


# ── chapters and summary ─────────────────────────────────────────────────────


def chapters_of(document: Book) -> list[dict]:
    own = plain(document["title"])
    kept = [c for c in document["chapters"] if plain(c["title"]) not in _FRONT and plain(c["title"]) != own and plain(c["title"])]
    return kept or list(document["chapters"])


def chapter(row: dict) -> str:
    """A chapter's name inside a sentence: what would end the sentence becomes a comma."""
    name = re.sub(r"[.!?]+(?=\s|$)", ",", row["title"]).strip(" ,")
    return f"{name} (page {row['page']})"


def chapters(document: Book, *, cut: bool) -> str:
    rows = chapters_of(document)
    if not rows:
        return f"Your library has {document['title']}, but no list of its chapters."
    said = [f"Your library lists {'at least ' if cut else ''}{len(rows)} {'chapter' if len(rows) == 1 else 'chapters'} for {document['title']}."]
    for i in range(0, len(rows), IN_ONE_SENTENCE):
        begin = "It begins with" if i == 0 and len(rows) > IN_ONE_SENTENCE else "It has" if i == 0 else "Then"
        line = f"{begin} {listed([chapter(r) for r in rows[i:i + IN_ONE_SENTENCE]])}."
        if sum(map(len, said)) + len(line) > MAX_CHARS - 200:
            break
        said.append(line)
    return " ".join(said)


def summary(document: Book, text: str) -> str:
    goes_on = " The summary goes on after that." if document["summary_truncated"] else ""
    return f"This is the library's summary of {document['title']}. {ended(text)}{goes_on}"


def no_summary(document: Book) -> str:
    title, rows = document["title"], chapters_of(document)
    said = [f"Your library has no summary of {title}."]
    if rows:
        said.append(f"Its chapters are {listed([chapter(r) for r in rows[:8]])}." if len(rows) <= 8
                    else f"Its chapters begin with {listed([chapter(r) for r in rows[:6]])}.")
    if document["topics"]:
        said.append(f"The library files it under {listed(document['topics'][:3])}.")
    return " ".join(said) if len(said) > 1 else f"{said[0]} It has no list of chapters either, so I can't say what it is about."


# ── pages and quotations ─────────────────────────────────────────────────────


def flat(text: str) -> str:
    """The text of a page as running text: a word that was cut at the end of a line is whole again."""
    return " ".join(re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", text).split())


def ended(text: str) -> str:
    return text if re.search(r"[.!?][\"')\]]*$", text) else f"{text}."


def cut(text: str, limit: int) -> tuple[str, bool]:
    """`text` within `limit`, at the end of a sentence when one is near, and whether anything went."""
    if len(text) <= limit:
        return text, False
    end = max(text.rfind(mark, 0, limit) for mark in (". ", "! ", "? "))
    return (text[:end + 1] if end > limit // 2 else text[:limit].rsplit(" ", 1)[0]), True


@dataclass(frozen=True)
class Read:
    """Pages as they may be given: their texts, and what has to be said about what is missing."""

    texts: list[tuple[int, str]]
    missing: list[str]


def read(rows: Sequence[dict], clean: Clean) -> Read:
    texts, left, shorter = [], False, False
    for row in rows:
        text, dropped = clean(flat(row["text"]))
        text, gone = cut(text, (MAX_CHARS - 400) // max(1, len(rows)))
        left, shorter = left or dropped, shorter or gone or row["text_truncated"]
        texts.append((row["page"], ended(text) if text else "There is no text on it that I can read out." if not dropped else ""))
    return Read(texts, [*(["That is not all of the text."] if shorter else []), *([LEFT_OUT] if left else [])])


def pages(document: Book, found: Read, first: int, last: int, *, too_many: bool) -> str:
    """The pages read out."""
    title = document["title"]
    named = f"page {first}" if first == last else f"pages {first} to {last}"
    said = [f"This is {named} of {title}." if not too_many else f"{THREE_AT_MOST} so this is {named} of {title}."]
    if last == document["page_count"]:
        said[0] = said[0][:-1] + ", the last one."
    for page, text in found.texts:
        said += [f"Page {page}."] if len(found.texts) > 1 else []
        said.append(text)
    return " ".join(s for s in [*said, *found.missing] if s)


def no_page(book: Book, page: int) -> str:
    return f"{book['title']} has {book['page_count']} pages, so there is no page {page}."


def place(rows: Sequence[dict]) -> str:
    """Where passages stand: "Notes on Fog, page 3, and Dry Rivers, pages 5 and 9"."""
    found: dict[str, list[int]] = {}
    for row in rows:
        found.setdefault(row["title"], [])
        if row["page"] not in found[row["title"]]:
            found[row["title"]].append(row["page"])
    parts = [f"{title}, {'page' if len(n) == 1 else 'pages'} {listed([str(p) for p in sorted(n)])}" for title, n in found.items()]
    return ", and ".join(parts) if len(parts) < 3 else f"{'; '.join(parts[:-1])}; and {parts[-1]}"


def quote(row: dict, clean: Clean) -> str:
    """The passage in its own words, for when no model could put it into others."""
    text, _ = clean(flat(row["text"]))
    text, _ = cut(text, QUOTE_CHARS)
    return f"The closest I found is in {row['title']}, page {row['page']}" + (f": \"{ended(text)}\"" if text else ".")


def may_cover(books: Sequence[Book]) -> str:
    return f"{'This book' if len(books) == 1 else 'These books'} may cover it: {listed([one(b) for b in books[:4]])}."


def no_passage(subject: str, title: str = "") -> str:
    where = f"in the pages of {title} that I searched" if title else "in the pages I searched"
    return f"I found nothing about {about(subject)} {where}. {NO_PROOF}"


def not_answered(rows: Sequence[dict]) -> str:
    return f"The passages I found don't answer that. The closest is in {place(rows[:1])}."
