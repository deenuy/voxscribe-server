"""The next call for a question about books, or its end. Every step is chosen by rule (VOX-OBS-007). Pure.

    step(ask, seen, clean=)     Look   one more call of a reading tool
                                Done   the answer, with no model: a fact, a list, chapters, a page, or why there is none
                                Write  one model call puts what came back into words; sources.py holds it to that

A question takes at most four calls. The library allows 30 a minute and a day's worth of text, so a refusal is said once
and nothing is asked again; when its text is used up, finding books still works and is used instead.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from app.local.agents.library import lines, shown, titles
from app.local.agents.library import words as w
from app.local.agents.library.recent import Recent, known
from app.local.agents.library.words import Ask
from app.local.cards import Card, Trouble
from app.local.connectors.library import MAX_CHAPTERS
from app.local.tools import builtin

LIMIT, MOST = 5, 10             # books or passages in one answer; the most the library gives
LAST_OFFSET = 40                # the furthest it goes
PAGES_AT_ONCE = 3
AUTHOR_CALLS = 3                # at most this many for the books of one author
MAX_QUERY = 300
SHORT_SUMMARY = 500             # characters: read out as it is, with no model
TO_WRITE_FROM = 5               # passages
TOO_MANY_CALLS, ALLOWANCE_USED, BAD_RANGE = "too_many_calls", "allowance_used", "bad_range"

# Books that can be known elsewhere: when the library cannot be asked at all, the question may go to the web.
ELSEWHERE = frozenset({w.TITLE, w.AUTHOR, w.YEAR, w.ABOUT})

Clean = lines.Clean


@dataclass(frozen=True)
class Seen:
    """One call that was made. `answer` is None when it gave nothing, and then `line` says why."""

    tool: str
    args: dict[str, Any]
    answer: dict[str, Any] | None
    code: str = ""
    line: str = ""


@dataclass(frozen=True)
class Look:
    tool: str
    args: dict[str, Any]


@dataclass(frozen=True)
class Done:
    text: str
    recent: Recent | None = None
    card: Card | None = None                # the same for a screen (shown.py)


@dataclass(frozen=True)
class Write:
    question: str
    texts: tuple[str, ...]                  # what the model is given, each one from outside
    rows: tuple[dict[str, Any], ...]        # the passages behind them; empty for a summary
    instead: str                            # said when the model gives nothing that can be used
    recent: Recent
    before: str = ""
    after: str = ""
    summary_of: str = ""                    # the title, when it is a summary


Step = Look | Done | Write


def step(ask: Ask, seen: Sequence[Seen], *, clean: Clean) -> Step:
    if ask.kind == w.NO_MORE:
        return Done(lines.NO_MORE)
    if seen and seen[-1].answer is None:
        return _failed(ask, seen, clean)
    if ask.kind == w.FIND:
        return _find(ask, seen)
    if ask.kind == w.BY:
        return _by(ask, seen)
    if ask.kind == w.PASSAGES:
        return _passages(ask, seen, clean)
    return _one_book(ask, seen, clean)


def _search(tool: str, query: str, limit: int, offset: int = 0) -> Look:
    return Look(tool, {"query": query[:MAX_QUERY].strip(), "limit": limit, **({"offset": offset} if offset else {})})


def _next(ask: Ask, answer: dict) -> Ask | None:
    after = answer.get("next_offset")
    return replace(ask, offset=after) if after and ask.offset < after <= LAST_OFFSET else None


def _about(books: Sequence[dict], more: Ask | None = None, page: int | None = None) -> Recent:
    """What is remembered for a moment: which book, and never a text of it."""
    book = {k: books[0][k] for k in _KEPT if k in books[0]} if len(books) == 1 else None
    return Recent(book=book, page=page, more=more, titles=known(b["title"] for b in books))


_KEPT = ("document_id", "title", "authors", "year", "doc_type", "page_count", "topics")


# ── lists of books ───────────────────────────────────────────────────────────


def _find(ask: Ask, seen: Sequence[Seen]) -> Step:
    if not seen:
        return _search(builtin.BOOKS_FIND, ask.subject, LIMIT, ask.offset)
    answer = seen[-1].answer
    books, more = answer["documents"], _next(ask, answer)
    if not books:
        return Done(lines.NO_MORE if ask.offset else lines.NOTHING_FOUND, card=shown.NOTHING)
    sure, weak = _judged(ask.subject, books)
    # Past the first that are only near, the rest is further away still.
    more = more if sure else None
    note = _join(lines.editions(sure), lines.ASK_FOR_MORE if more else "")
    return Done(lines.on(ask.subject, sure, weak, yes=ask.yes_no, more=more is not None, further=ask.offset > 0),
                _about(sure or weak[:3], more), shown.books(sure or weak[:3], closest=not sure, more=more is not None, note=note))


def _judged(subject: str, books: Sequence[dict]) -> tuple[list[dict], list[dict]]:
    sure = [b for b in books if titles.on_subject(subject, b)]
    return sure, [b for b in books if b not in sure]


def _by(ask: Ask, seen: Sequence[Seen]) -> Step:
    if not seen:
        return _search(builtin.BOOKS_FIND, ask.subject, MOST)
    after = _next(replace(ask, offset=seen[-1].args.get("offset", 0)), seen[-1].answer)
    going_on = after is not None and any(titles.holds_name(ask.subject, b) for b in seen[-1].answer["documents"])
    if going_on and len(seen) < AUTHOR_CALLS:
        return _search(builtin.BOOKS_FIND, ask.subject, MOST, after.offset)
    return _by_author(ask, seen, or_more=going_on)


def _by_author(ask: Ask, seen: Sequence[Seen], *, or_more: bool) -> Done:
    found = {b["document_id"]: b for s in seen for b in s.answer["documents"] if titles.holds_name(ask.subject, b)}
    books = list(found.values())
    return Done(lines.by(ask.subject, books, yes=ask.yes_no, or_more=or_more), _about(books) if books else None,
                shown.books(books, more=or_more, note=lines.editions(books)))


# ── what the books say ───────────────────────────────────────────────────────


def _closeness(subject: str, row: dict) -> int:
    return len(titles.found_in(titles.content(subject), " ".join([row["text"], row["section"], *row["words_matched"]])))


def _passages(ask: Ask, seen: Sequence[Seen], clean: Clean) -> Step:
    if not seen:
        return _search(builtin.BOOKS_PASSAGES, ask.subject, LIMIT, ask.offset)
    if seen[-1].tool == builtin.BOOKS_FIND:         # no passage could be had: a title or a summary may still name it
        why = seen[0].line or lines.no_passage(ask.subject)
        if sure := _judged(ask.subject, seen[-1].answer["documents"])[0]:
            return Done(f"{why} {lines.may_cover(sure)}", _about(sure), shown.books(sure, closest=True, note=why))
        return _only_near(ask, seen[0], clean)
    rows, more = seen[-1].answer["passages"], _next(ask, seen[-1].answer)
    near = [r for r in rows if _closeness(ask.subject, r)]
    if not near:                                    # near in meaning at best, and a made-up word gets that too
        return Done(lines.NO_MORE) if ask.offset else _search(builtin.BOOKS_FIND, ask.subject, LIMIT)
    return _write(ask, f"What do these passages say about {ask.subject}?" if ask.offset else "", near, more, clean)


def _only_near(ask: Ask, passages: Seen, clean: Clean) -> Done:
    rows = (passages.answer or {}).get("passages", [])
    said = passages.line or lines.no_passage(ask.subject)
    if not rows:
        return Done(said, card=Trouble(reasonCode=passages.code) if passages.answer is None else shown.NOTHING)
    return Done(f"{said} The closest is in {lines.place(rows[:1])}.", _about(rows[:1], page=rows[0]["page"]),
                shown.passages(rows[:1], clean, note=said))


def _write(ask: Ask, question: str, rows: Sequence[dict], more: Ask | None, clean: Clean, before: str = "", after: str = "") -> Write:
    rows = tuple(rows[:TO_WRITE_FROM])
    texts = tuple(f"Passage {n}, from {r['title']}{', ' + r['section'] if r['section'] else ''}:\n{lines.flat(r['text'])}"
                  for n, r in enumerate(rows, 1))
    return Write(question, texts, rows, lines.quote(rows[0], clean), Recent(more=more), before, after)


def cited(recent: Recent, used: Sequence[dict]) -> Recent:
    """What an answer was about, now that it is known which passages it stands on."""
    books = {r["document_id"]: r for r in used}
    return replace(_about(list(books.values()), recent.more, used[0]["page"]), book=recent.book or _about(list(books.values())).book)


# ── one book ─────────────────────────────────────────────────────────────────


def _one_book(ask: Ask, seen: Sequence[Seen], clean: Clean) -> Step:
    rest = list(seen)
    if ask.document is not None and "page_count" in ask.document and ask.kind not in (w.AUTHOR, w.YEAR, w.LENGTH):
        choice = titles.Choice(ask.document)
    else:                       # a fact is read again and not taken from memory, so that the call is on record
        if not rest:
            return _search(builtin.BOOKS_FIND, ask.book, LIMIT)
        books = rest.pop(0).answer["documents"]
        choice = titles.choose(ask.book, books, (ask.document or {}).get("document_id"))
        if choice is None:
            return _no_title(ask, books)
    before = lines.near(choice.book) if choice.close else ""
    after = " ".join(filter(None, [lines.also(choice.editions, pages=ask.kind == w.PAGES) if choice.editions else "",
                                   lines.also_fits(choice.others) if choice.others else ""]))
    if ask.kind in _FACTS:
        fact = lines.have(choice.book, yes=ask.yes_no) if ask.kind == w.TITLE else _FACTS[ask.kind](choice.book)
        if ask.kind == w.AUTHOR and not choice.others:
            after = ""                              # the editions of one book have its authors
        return Done(_join(before, fact, after), _about([choice.book]),
                    shown.books([choice.book], asked=_ASKED.get(ask.kind), closest=choice.close, note=after))
    take = {w.CHAPTERS: _chapters, w.ABOUT: _summary, w.PAGES: _pages, w.WITHIN: _within}[ask.kind]
    return take(ask, choice, rest, before, after, clean)


_ASKED: dict[str, shown.Fact] = {w.AUTHOR: "authors", w.YEAR: "year", w.LENGTH: "pages"}
_FACTS = {w.TITLE: lines.have, w.AUTHOR: lines.author, w.YEAR: lines.year, w.LENGTH: lines.length}


def _join(*parts: str) -> str:
    return " ".join(p for p in parts if p)


def _no_title(ask: Ask, books: Sequence[dict]) -> Done:
    """No title bears the name; perhaps it is an author's."""
    theirs = [b for b in books if titles.holds_name(ask.book, b)]
    if theirs:
        said = lines.by(ask.book, theirs, yes=False, or_more=False)
        return Done(said if ask.kind == w.TITLE else f"I found no book with that title. {said}", _about(theirs),
                    shown.books(theirs, note="" if ask.kind == w.TITLE else "I found no book with that title. These are by an author of that name."))
    return Done(lines.NO_SUCH_TITLE, card=shown.NOTHING)


def _details(book: dict) -> Look:
    return Look(builtin.BOOKS_DETAILS, {"document_id": book["document_id"]})


def _chapters(ask: Ask, choice: titles.Choice, seen: Sequence[Seen], before: str, after: str, clean: Clean) -> Step:
    if not seen:
        return _details(choice.book)
    document = seen[-1].answer
    cut = len(document["chapters"]) >= MAX_CHAPTERS
    return Done(_join(before, lines.chapters(document, cut=cut), after), _about([choice.book]),
                shown.outline(document, more=cut, note=_join(before, after)) if document["chapters"] else shown.NOTHING)


def _summary(ask: Ask, choice: titles.Choice, seen: Sequence[Seen], before: str, after: str, clean: Clean) -> Step:
    if not seen:
        return _details(choice.book)
    document, recent = seen[-1].answer, _about([choice.book])
    if not document["summary"].strip():
        if len(seen) == 1 and choice.editions:      # the other edition may have one, and says so
            return _details(choice.editions[0])
        return Done(_join(before, lines.no_summary(seen[0].answer), after), recent, _instead_of_a_summary(seen[0].answer))
    if len(seen) == 2:
        before, after = _join(before, f"Your library has no summary of {choice.book['title']}, but it has one of another edition."), ""
    text, dropped = clean(lines.flat(document["summary"]))
    if not text:
        return Done(_join(before, lines.no_summary(seen[0].answer), after), recent, _instead_of_a_summary(seen[0].answer))
    left_out = lines.LEFT_OUT if dropped else ""
    if len(text) <= SHORT_SUMMARY:
        return Done(_join(before, lines.summary(document, text), left_out, after), recent,
                    shown.summary(document["title"], text, note=_join(before, left_out, after)))
    short, _ = lines.cut(text, SHORT_SUMMARY)
    return Write(f"What is {document['title']} about?", (f"The library's summary of {document['title']}:\n{text}",), (),
                 lines.summary({**document, "summary_truncated": True}, short), recent, before,
                 _join(f"That's from the library's summary of {document['title']}.", after), document["title"])


def _instead_of_a_summary(document: dict) -> Card:
    title = document["title"]
    return shown.outline(document, more=False, note=f"Your library has no summary of {title}. These are its chapters.") if document["chapters"] else shown.NOTHING


def _pages(ask: Ask, choice: titles.Choice, seen: Sequence[Seen], before: str, after: str, clean: Clean) -> Step:
    book, count = choice.book, choice.book["page_count"]
    first, last = (count, count) if ask.first == w.LAST_PAGE else sorted((ask.first, ask.last))
    if not 1 <= first <= count:
        return Done(_join(before, lines.no_page(book, first)), _about([book]), shown.NOTHING)
    last = min(last, count)
    too_many = last - first >= PAGES_AT_ONCE
    last = min(last, first + PAGES_AT_ONCE - 1)
    if not seen:
        return Look(builtin.BOOKS_PAGE, {"document_id": book["document_id"], "start_page": first, "end_page": last})
    rows = seen[-1].answer["pages"]
    if not rows:
        return Done(_join(before, f"Your library has no text for page {first} of {book['title']}."), _about([book]), shown.NOTHING)
    more = replace(ask, first=last + 1, last=min(last + 1 + last - first, count), document=dict(book)) if last < count else None
    read = lines.read(rows, clean)
    note = _join(before, f"{lines.THREE_AT_MOST} so there is more to read." if too_many else "", *read.missing, after)
    return Done(_join(before, lines.pages(book, read, first, last, too_many=too_many), after), _about([book], more, last),
                shown.pages(book["title"], read.texts, note))


def _within(ask: Ask, choice: titles.Choice, seen: Sequence[Seen], before: str, after: str, clean: Clean) -> Step:
    """The library cannot search one book, so the title's words go along and what other books say is left out."""
    title = choice.book["title"]
    if not seen:
        return _search(builtin.BOOKS_PASSAGES, f"{title} {ask.subject}", MOST)
    enough = (len(titles.content(ask.subject)) + 1) // 2
    rows = [r for s in seen for r in s.answer["passages"] if _closeness(ask.subject, r) >= enough]
    mine = [r for r in rows if r["document_id"] == choice.book["document_id"]]
    if not mine and len(seen) == 1 and (further := _next(ask, seen[-1].answer)) is not None:
        return _search(builtin.BOOKS_PASSAGES, f"{title} {ask.subject}", MOST, further.offset)
    question = f"What does {title} say about {ask.subject}?"
    if mine:
        return replace(_write(ask, question, mine, None, clean, before), recent=_about([choice.book]))
    others = {b["document_id"] for b in choice.editions}
    if theirs := [r for r in rows if r["document_id"] in others]:
        return _write(ask, question, theirs, None, clean, _join(before, f"I found nothing about it in {title} itself, but in another edition."))
    return Done(_join(before, lines.no_passage(ask.subject, title)), _about([choice.book]), shown.NOTHING)


# ── a call that gave nothing ─────────────────────────────────────────────────


def _failed(ask: Ask, seen: Sequence[Seen], clean: Clean) -> Step:
    last = seen[-1]
    if last.code == ALLOWANCE_USED and ask.kind == w.PASSAGES and last.tool == builtin.BOOKS_PASSAGES:
        return _search(builtin.BOOKS_FIND, ask.subject, LIMIT)
    if last.tool == builtin.BOOKS_FIND and len(seen) > 1 and ask.kind == w.PASSAGES:
        return _only_near(ask, seen[0], clean)
    if ask.kind == w.BY and len(seen) > 1:
        return _by_author(ask, seen[:-1], or_more=True)
    if ask.kind == w.ABOUT and seen[-2:-1] and seen[-2].tool == last.tool:      # only the other edition could not be read
        return Done(lines.no_summary(seen[-2].answer), card=_instead_of_a_summary(seen[-2].answer))
    if last.code == BAD_RANGE:
        return Done(f"I can't find that page in {ask.book}.", card=shown.NOTHING)
    found = seen[0].answer["documents"] if len(seen) > 1 and seen[0].tool == builtin.BOOKS_FIND and seen[0].answer else []
    choice = titles.choose(ask.book, found) if ask.kind == w.ABOUT else None
    if choice is not None:                          # what finding it already told
        return Done(f"{last.line} {lines.have(choice.book, yes=False)}", _about([choice.book]), shown.books([choice.book], note=last.line))
    return Done(last.line, card=Trouble(reasonCode=last.code))

