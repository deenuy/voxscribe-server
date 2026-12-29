"""A list from a tool as one place in the evidence: whole, in order, and counted by code, not by a model."""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, datetime, tzinfo
from typing import NamedTuple

from app.local.ask import own
from app.local.ask.tools.base import passage

MOST_CHARS = 3_200
_NUMBERS = "no one two three four five six seven eight nine ten".split()


def counted(n: int, one: str, many: str) -> str:
    return f"{_NUMBERS[n] if n < len(_NUMBERS) else n} {one if n == 1 else many}"


def when(at: datetime | date, tz: tzinfo) -> str:
    if isinstance(at, datetime):
        here = at.astimezone(tz)
        return f"{own.day(here)}, {here:%H:%M}"
    return own.day(at)


def iso(at: datetime | date | None, tz: tzinfo) -> str | None:
    """As a record of a block has it: an instant with the offset of the person's own time zone, or a day."""
    return None if at is None else at.astimezone(tz).isoformat(timespec="seconds") if isinstance(at, datetime) else at.isoformat()


MOST_ITEMS = 50                 # records that go along with the text
MOST_ANSWERED = 10              # lines of an answer. The rest is counted, and the page shows all of it on request


def listed(kind: str, source: str, title: str, lines: Sequence[str], unit: tuple[str, str], *, some: str, none: str, days: Iterable[date] = (), more: bool = False, items: Sequence[dict] = (), **ref) -> dict:
    """`items`: the records themselves, for the blocks of the answer (answer/build.py). They stay in this turn. `none` is the sentence for an empty list; `some` the one for a list with entries, with {count} in it. `days`: the
    day of each entry, so that "two on Monday" can be checked as well as "seven in all"."""
    count = f"{'at least ' if more else ''}{counted(len(lines), *unit)}"
    place = told(kind, source, title, [Told(some.format(count=count) if lines else none, tuple(lines))], **ref)
    text, shown = "", 0
    for line in lines:
        if len(text) + len(line) > MOST_CHARS:
            break
        text, shown = f"{text}\n- {line}", shown + 1
    # A model judges a sentence by these words, so an empty list says that it is empty in more than a number.
    head = f"{title}: {count}." + ("" if lines else f" {none}")
    left = f"\n{len(lines) - shown} more are not shown here." if shown < len(lines) else ""
    return place | {"items": list(items)[:MOST_ITEMS], "more": more or len(items) > MOST_ITEMS, "text": f"{head}{text}{left}", "counts": [] if more else sorted({len(lines), *Counter(days).values()})}


class Told(NamedTuple):
    """A sentence, the lines under it, and what else has to be known. shelf.Told has the same names."""

    head: str
    rows: tuple[str, ...] = ()
    note: str = ""
    text: str = ""


def told(kind: str, source: str, title: str, parts: Sequence, *, most: int | None = None, **ref) -> dict:
    """One place whose answer code has written. `answer` is what is said, `full` everything there is, which is read again
    when it is asked for and never kept, and `rest` how the page offers it."""
    most, answer, full, rest = most or MOST_ANSWERED, [], [], None
    for p in parts:
        rows = [flat(r) for r in p.rows]
        shown = rows if len(rows) <= most else rows[:most]
        answer += [cited(p.head), "\n".join([*(f"- {r} [1]" for r in shown), *([f"- and {len(rows) - most} more [1]"] if shown is not rows else [])]), cited(p.note)]
        full += [p.head, "\n".join(f"- {r}" for r in rows), p.note, p.text]
        if shown is not rows:
            rest = {"label": f"Show all {len(rows)}", "open": False}
        elif p.text:
            rest = {"label": "Show the page" if p.text.count("\nPage ") == 0 else "Show the pages", "open": True}
    # A list follows its sentence without a gap when the whole is read as text.
    whole = re.sub(r"\n\n(?=- )", "\n", "\n\n".join(filter(None, full)))
    return passage(kind, source, title, title, whole[:MOST_CHARS], **ref) | {"counts": [], "answer": "\n\n".join(filter(None, answer)), "full": whole, "rest": rest}


def cited(text: str) -> str:
    """The sentence with its place. Of several the last has it, after its full stop, and it holds for all of them."""
    text = flat(text)
    if not text:
        return ""
    return f"{text[:-1]} [1]{text[-1]}" if text[-1] in ".!" and not re.search(r"[.!?]\s+[A-Z]", text) else f"{text} [1]"


def flat(line: str) -> str:
    """A title is text from outside: nothing in it is a citation or a mark of layout."""
    return " ".join(line.translate(str.maketrans({"[": "(", "]": ")", "|": "/", "*": "", "`": ""})).split())
