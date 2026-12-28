"""Which book is meant, and whether a book is on a subject. Pure.

The library nearly always returns something, so what it returns is judged here: by the title, the
authors and the topics, never by the order alone.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

Book = Mapping          # as app/local/connectors/library.py shapes it

EXACT, SAME_WORK, BEGINS, INSIDE, CLOSE = 5, 4, 3, 2, 1
_CLOSE_ENOUGH = 0.86    # "AI power search" is AI-Powered Search; "June" is not Dune

_SMALL = frozenset("""a an and any are about as at be by can did do does for from had has have how i in into is it its me my of on or our
    say should so some that the their them there these they this to us was we were what when where which who why will with would you your
    book books find anything something subject topic before after between during than then best way ways""".split())
_ORDINAL = r"(?:\d+(?:st|nd|rd|th)|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|new|revised|updated|international)"
_EARLY = re.compile(r"\b(?:meap|early (?:access|release)|raw and unedited|draft|preprint|manuscript)\b")
_EDITION = re.compile(rf"\s*\b(?:(?:meap|early (?:access|release)|raw and unedited|draft|preprint|manuscript)(?: (?:edition|version))?(?: v?\d+)?"
                      rf"|(?:{_ORDINAL} )+(?:edition|ed)|edition \d+|version \d+|v\d+)\b")


def plain(text: str) -> str:
    """The words alone: no case, accent or punctuation."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", bare))


def telling(text: str) -> list[str]:
    """The words that say something."""
    return [w for w in plain(text).split() if w not in _SMALL]


def content(text: str) -> list[str]:
    """The same, or all of them when none does."""
    return telling(text) or plain(text).split()


def same_word(a: str, b: str) -> bool:
    """One word in two forms: "leaders" and "leadership", "test" and "testing"."""
    if a == b:
        return True
    shorter = min(len(a), len(b))
    return shorter >= 4 and a[:max(4, shorter - 1)] == b[:max(4, shorter - 1)]


def found_in(words: Iterable[str], text: str) -> list[str]:
    there = set(plain(text).split())
    return [w for w in words if any(same_word(w, t) for t in there)]


def work(title: str) -> str:
    """The title without what names an edition of it."""
    whole = plain(title)
    return " ".join(_EDITION.sub(" ", whole).split()) or whole


def is_early(title: str) -> bool:
    return _EARLY.search(plain(title)) is not None


def rank(asked: str, title: str) -> int:
    """How well `title` bears the name that was asked for; 0 when it does not."""
    p, t = plain(asked), plain(title)
    if not p or not t:
        return 0
    if p == t or work(asked) != p and f" {p} " in f" {t} ":         # an edition was named, and this is it
        return EXACT
    if work(asked) == work(title):
        return SAME_WORK
    if t.startswith(f"{p} "):
        return BEGINS
    whole = work(title)
    if f" {p} " in f" {t} " or " " in whole and f" {whole} " in f" {p} ":
        return INSIDE
    words = content(asked)
    if len(words) > 1 and set(words) <= set(t.split()):
        return INSIDE
    return CLOSE if SequenceMatcher(None, p, whole).ratio() >= _CLOSE_ENOUGH else 0


def holds_name(name: str, book: Book) -> bool:
    """Whether one author of the book bears this name, or this part of it. "D. Turnbull" is Doug Turnbull."""
    asked = plain(name).split()

    def bears(author: str) -> bool:
        parts = plain(author).split()
        return all(any(w == p or 1 in (len(w), len(p)) and w[0] == p[0] for p in parts) for w in asked)

    return any(len(w) > 1 for w in asked) and any(bears(a) for a in book["authors"])


def same_work(a: Book, b: Book) -> bool:
    """Two editions of one book: one title, and an author in common when both name any."""
    if work(a["title"]) != work(b["title"]):
        return False
    first, second = ({plain(n) for n in x["authors"]} for x in (a, b))
    return not first or not second or bool(first & second)


@dataclass(frozen=True)
class Choice:
    book: Book
    editions: tuple[Book, ...] = ()     # other editions of it
    others: tuple[Book, ...] = ()       # other books that fit the words as well
    close: bool = False                 # no title has the words; this one is only near them


def choose(asked: str, books: Sequence[Book], document_id: int | None = None) -> Choice | None:
    """The book that was asked for: the exact title first, then a finished book before an early version, then the newest year."""
    ranked = [(document_id == b["document_id"], rank(asked, b["title"]), not is_early(b["title"]), b["year"] or 0, -i)
              for i, b in enumerate(books)]
    fits = [r for r in ranked if r[0] or r[1]]
    if not fits:
        return None
    best = max(fits)
    book = books[-best[4]]
    editions = tuple(b for b in books if b is not book and same_work(b, book))
    others = tuple(books[-r[4]] for r in fits if r[1] == best[1] <= BEGINS and books[-r[4]] is not book and books[-r[4]] not in editions)
    return Choice(book, editions, others, close=not best[0] and best[1] == CLOSE)


def on_subject(subject: str, book: Book) -> bool:
    """Whether the book is on the subject by what is known of it. A match by meaning alone is no yes."""
    words = content(subject)
    here = found_in(words, " ".join([book["title"], *book["topics"], *book["authors"]]))
    if len(here) == len(words):
        return True
    return book.get("matched_by") == "summary" or book.get("matched_by") == "name" and bool(here)
