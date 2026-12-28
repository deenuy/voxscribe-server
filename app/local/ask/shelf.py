"""Questions that the library's own records answer: chapters, authors, pages, what a book is about, what is there on a subject.

The words, the steps and what counts as a match are the assistant's (app/local/agents/library/): one set of rules, so a
question gets the same answer here as when it is spoken. This file only takes the steps through Ask's own reader of the
library, which counts the day's text, and writes the answer as a list for a page. No model has a part in it.

    asks(question)          what is asked, or None: these words are not for the library's records
    look_up(look, wanted)    Told: an answer, whole, with everything it has behind it. Or Rows: passages for a writer
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.local import cards
from app.local.agents.library import lines, steps, titles, words
from app.local.agents.library.words import Ask
from app.local.ask import library, rules
from app.local.ask.tools.base import Look, Unavailable
from app.local.connectors.catalog import CONNECTORS
from app.local.tools import builtin

MOST_CALLS = 5
MOST_CHAPTERS = 25              # in an answer; the rest is behind "Show all"
OTHERS = 4                      # passages of other books, when the one that was asked about has none
_SAYS = next(c.lines for c in CONNECTORS if c.name == "books")
_TITLED = re.compile(r"\s*(?:who\s+(?:wrote|is\s+the\s+author\s+of|are\s+the\s+authors\s+of|authored))\s+(?P<book>[^?]+?)[\s?.!]*", re.I)
_IT = re.compile(r"\b(?:it|this book|that book|the book)\b", re.I)


@dataclass(frozen=True)
class Told:
    """`rows` is the whole list; `text` a text that is too long to be kept with the answer, such as a page."""

    head: str
    rows: tuple[str, ...] = ()
    note: str = ""
    text: str = ""
    known: bool = True          # False: the library has no such book, so the words may name something else


@dataclass(frozen=True)
class Rows:
    passages: tuple[dict, ...]
    note: str = ""              # told beside the answer
    asks: str = ""              # they are of other books than the one that was asked about: what those can be asked


@dataclass(frozen=True)
class Wanted:
    """`pick` narrows the list that the library gives: one chapter, the chapters on something, the newest book."""

    ask: Ask
    pick: str = ""
    what: str = ""


_EVERY = re.compile(r"\s*(?:how\s+many|which|what|list|show(?:\s+me)?)\s+(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?books(?:\s+(?:do\s+i\s+have|are\s+(?:there\s+)?in\s+my\s+library|have\s+i(?:\s+got)?))?[\s?.!]*", re.I)
_HAVE = re.compile(r"\s*(?:do\s+i\s+have|have\s+i\s+got|is\s+there)\s+(?P<book>[^?]+?)(?:\s+in\s+my\s+library)?[\s?.!]*", re.I)
_CHAPTER = re.compile(r"\b(?:chapter\s+(?P<n>\d{1,3})|the\s+(?P<end>first|last)\s+chapter)\s+(?:of|in|from)\s+(?P<book>[^?]+?)(?:\s+(?:about|called|named|on))?[\s?.!]*$", re.I)
_HAS_ONE = re.compile(r"\s*(?:does|is\s+there\s+in)\s+(?P<book>.+?)\s+(?:have|has)\s+(?:a|any)\s+chapters?\s+(?:on|about)\s+(?P<what>[^?]+?)[\s?.!]*", re.I)
_WROTE = re.compile(r"\s*[Ww]hat\s+(?:books?\s+)?(?:did|has|have)\s+(?P<who>[A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]*){1,3})\s+(?:write|written)[\s?.!]*")
_NEWEST = re.compile(r"\b(?P<which>newest|latest|most\s+recent|oldest|earliest)\s+(?:books?\s+)?by\s+(?P<who>[^?]+?)[\s?.!]*$", re.I)


def asks(question: str) -> tuple[Wanted, ...] | None:
    pieces = [p.strip() for p in rules.SPLIT.split(question) if p.strip(" ?.!,")]
    if len(pieces) == 1:
        found = _one(question)
        return (found,) if found else None
    first = _one(pieces[0])
    if first is None or len(pieces) > rules.MOST_PARTS:
        return None
    more = [_one(_IT.sub(f'the book "{first.ask.book}"', p) if first.ask.book else p) for p in pieces[1:]]
    if all(more):
        return (first, *more)
    whole = _one(question)      # "what does it say about ropes and how they are kept" is one subject
    return (whole,) if whole is not None and whole.ask.kind in (words.WITHIN, words.PASSAGES) else None


def _one(question: str) -> Wanted | None:
    """The assistant's rules, and before them what only a page is asked: a person types what they would not say."""
    if _EVERY.fullmatch(question):
        return Wanted(Ask(words.FIND), "every")
    if m := _CHAPTER.search(question):
        return _of_book(words.CHAPTERS, m["book"], "chapter", m["n"] or m["end"].lower())
    if m := _HAS_ONE.fullmatch(question):
        return _of_book(words.CHAPTERS, m["book"], "on", m["what"])
    if m := _WROTE.fullmatch(question):
        return Wanted(Ask(words.BY, subject=m["who"]))
    if m := _NEWEST.search(question):
        return Wanted(Ask(words.BY, subject=m["who"]), "newest" if m["which"].lower() in ("newest", "latest") or "recent" in m["which"].lower() else "oldest")
    if (found := words.read(question)) is not None:
        return None if found.kind == words.NO_MORE or found.document is None and not (found.book or found.subject) else Wanted(found)
    # "Who wrote Hamlet" is no question for the library. Words with the look of a title may be one, and are looked up.
    for form, said in ((_TITLED, 'who wrote the book "{}"'), (_HAVE, 'do I have the book "{}"')):
        if (m := form.fullmatch(question)) and words.looks_like_title(m["book"]) and (found := words.read(said.format(m["book"]))) is not None:
            return Wanted(found)
    return None


def _of_book(kind: str, book: str, pick: str, what: str) -> Wanted | None:
    named = words.read(f'what are the chapters of "{book.strip()}"')
    return Wanted(replace(named, kind=kind), pick, what) if named is not None and named.book else None


async def look_up(look: Look, wanted: Wanted) -> Told | Rows:
    if wanted.pick == "every":
        return Told("The library cannot list or count all of its books. Ask for a subject, a title or an author.")
    found = await _look_up(look, wanted.ask)
    if isinstance(found, Told) and wanted.ask.kind == words.FIND and not found.rows:
        return await _mentioned(look, wanted.ask, found)
    return _picked(wanted, found) if wanted.pick and isinstance(found, Told) and found.rows else found


async def _mentioned(look: Look, asked: Ask, none: Told) -> Told:
    """No book is on it by its title, author or subjects. One may still speak of it, and "none" alone would be wrong."""
    try:
        rows = (await library.call(look, builtin.BOOKS_PASSAGES, {"query": asked.subject, "limit": OTHERS}))["passages"]
    except Unavailable:
        return none
    need = titles.content(asked.subject)
    pages: dict[str, list[int]] = {}
    for r in rows:
        if need and len(titles.found_in(need, f"{r['text']} {r['section']}")) == len(need):
            pages.setdefault(r["title"], []).append(r["page"])
    return Told(f"{none.head[:-1]}, but these pages speak of it.", tuple(f"{t}, page {lines.listed([str(p) for p in sorted(set(ps))])}" for t, ps in pages.items()),
                "There may be more pages, because only the nearest were looked at.") if pages else none


def _picked(wanted: Wanted, found: Told) -> Told:
    book, rows = wanted.ask.book, found.rows
    if wanted.pick == "chapter":
        of = re.sub(r"^Your library lists .*? for (.*)\.$", r"\1", found.head)
        n = {"first": 1, "last": len(rows)}.get(wanted.what) or int(wanted.what)
        numbered = next((r for r in rows if re.match(rf"(?:chapter\s+)?{n}\b[\s.:]", r, re.I)), None)
        if numbered is None and any(re.match(r"(?:chapter\s+)?\d+\b[\s.:]", r, re.I) for r in rows) or not 1 <= n <= len(rows) and numbered is None:
            return Told(f"The library lists no chapter {n} for {of}.")
        if wanted.what in ("first", "last"):
            return Told(f"The {wanted.what} chapter in the library's list for {of} is {rows[n - 1]}.")
        return Told(f"Chapter {n} of {of} is {numbered}." if numbered else f"The library's list for {of} has no chapter numbers. Its entry {n} is {rows[n - 1]}.")
    if wanted.pick == "on":
        need = titles.content(wanted.what)
        fit = tuple(r for r in rows if titles.found_in(need, r))
        return Told(f"These chapters of {book} have it in their title." if len(fit) > 1 else f"Yes, this chapter of {book} has it in its title.", fit) if fit else Told(
            f"No chapter title of {book} names {wanted.what}. A chapter may still speak of it.")
    year = lambda r: int(m[1]) if (m := re.search(r", (\d{4})$", r)) else None     # noqa: E731
    dated = [r for r in rows if year(r)]
    if not dated:
        return replace(found, note="The library gives no year for any of them.")
    best = (max if wanted.pick == "newest" else min)(dated, key=year)
    return Told(f"The {wanted.pick} book by {wanted.ask.subject} in your library is {best}.")


async def _look_up(look: Look, asked: Ask) -> Told | Rows:
    seen: list[steps.Seen] = []
    while True:
        step = steps.step(asked, seen, clean=lambda text: (text, False))
        if not isinstance(step, steps.Look) or len(seen) >= MOST_CALLS:
            break
        try:
            seen.append(steps.Seen(step.tool, step.args, await library.call(look, step.tool, step.args)))
        except Unavailable as exc:
            if not seen:
                raise
            seen.append(steps.Seen(step.tool, step.args, None, exc.code, _SAYS.get(exc.code, "The library could not be read further.")))
    if isinstance(step, steps.Write) and step.rows:
        return Rows(step.rows, step.before)
    if isinstance(step, steps.Write):
        return Told(" ".join(filter(None, (step.before, step.instead))))
    if asked.kind == words.WITHIN and step.recent is not None:
        return await _elsewhere(look, asked, step.recent.book["title"], seen)
    return _told(asked, step, seen)


async def _elsewhere(look: Look, asked: Ask, title: str, seen: Sequence[steps.Seen]) -> Told | Rows:
    """The book says nothing of it. What others say is another answer, and is told as that."""
    subject, enough = asked.subject, (len(titles.content(asked.subject)) + 1) // 2
    rows = [r for s in seen if s.tool == builtin.BOOKS_PASSAGES and s.answer for r in s.answer["passages"]]
    rows += (await library.call(look, builtin.BOOKS_PASSAGES, {"query": subject, "limit": OTHERS}))["passages"]
    near = {(r["document_id"], r["page"], r["text"][:60]): r for r in rows
            if r["title"] != title and len(titles.found_in(titles.content(subject), f"{r['text']} {r['section']}")) >= max(1, enough)}
    if near:
        return Rows(tuple(near.values())[:OTHERS], f"I found nothing about {subject} in {title}. This is what other books say.", asks=f"What do these books say about {subject}?")
    return Told(f"I found nothing about {subject} in {title}, and nothing in your other books.")


# ── the answer for a page ────────────────────────────────────────────────────


def _told(asked: Ask, done: steps.Done, seen: Sequence[steps.Seen]) -> Told:
    card = done.card
    if isinstance(card, cards.Trouble):
        raise Unavailable(card.reasonCode or "failed")
    if isinstance(card, cards.Outline):
        rows = tuple(f"{i.title}{f', page {i.page}' if i.page else ''}" for i in card.items)
        many = f"{'at least ' if card.more else ''}{len(rows)} {'chapter' if len(rows) == 1 else 'chapters'}"
        return Told(f"Your library lists {many} for {card.title}." if asked.kind == words.CHAPTERS else f"Your library has no summary of {card.title}. It lists {many}.",
                    rows, _note(card.note) if asked.kind == words.CHAPTERS else "")
    if isinstance(card, cards.Books):
        return _books(asked, done, card)
    if isinstance(card, cards.Passages) and asked.kind == words.PAGES:
        pages = [i.page for i in card.items]
        named = f"page {pages[0]}" if len(pages) == 1 else f"pages {pages[0]} to {pages[-1]}"
        full = next((s.answer["pages"] for s in reversed(seen) if s.answer and "pages" in s.answer), [])
        return Told(f"This is {named} of {card.items[0].title}.", note=_note(card.note),
                    text="\n\n".join(f"Page {p['page']}\n{p['text']}{' (The page goes on.)' if p['text_truncated'] else ''}" for p in full))
    return Told(done.text)


def _books(asked: Ask, done: steps.Done, card: cards.Books) -> Told:
    n, yes = len(card.items), "Yes, you" if asked.yes_no else "You"
    if asked.kind == words.BY:
        if not n:
            return Told(f"I found no book in your library that names {asked.subject} as an author.", known=False)
        rows = tuple(_line(b, but=asked.subject) for b in card.items)
        more = "The library cannot search by author alone, so there may be more." if card.more else ""
        return Told(f"{yes} have {'at least ' if card.more else ''}{n} {'book' if n == 1 else 'books'} by {asked.subject}.", rows, f"{more} {_note(card.note)}".strip())
    if asked.kind == words.FIND:
        if not n or card.closest:           # near in meaning at best: a word that nobody knows gets that too
            return Told(f"You have no book on {asked.subject} in your library.")
        more = "There are more than these." if card.more else ""
        return Told(f"{yes} have {'at least ' if card.more else ''}{n} {'book' if n == 1 else 'books'} on {asked.subject}.", tuple(map(_line, card.items)), f"{more} {_note(card.note)}".strip())
    if not n:
        named = asked.book or asked.subject
        known = "document_id" in ((done.recent.book if done.recent else None) or {})
        if known:                           # the book is there, and what was asked of it is not
            return Told(done.text)
        return Told(f"I found nothing about {asked.subject} in your books." if asked.kind == words.PASSAGES else f"You have no book called {named} in your library.", known=False)
    return Told(done.text)


def _line(book: cards.Book, but: str = "") -> str:
    """"Tides, by Bo Mist, 2008"; in the list of one author only who else wrote it."""
    names = [a for a in book.authors if not but or not titles.holds_name(but, {"authors": [a]})]
    return ", ".join(filter(None, (book.title, f"{'with' if but else 'by'} {lines.listed(names)}" if names else "", str(book.year or ""))))


def _note(note: str | None) -> str:
    return (note or "").replace(lines.ASK_FOR_MORE, "").strip()
