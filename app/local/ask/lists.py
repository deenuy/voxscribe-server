"""A list from a tool as one place in the evidence: whole, in order, and counted by code, not by a model."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import date, datetime, tzinfo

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


MOST_ANSWERED = 40


def listed(kind: str, source: str, title: str, lines: Sequence[str], unit: tuple[str, str], *, where: str, days: Iterable[date] = (), more: bool = False, **ref) -> dict:
    """`where` ends the sentence "You have two events ..." or "There is nothing ...". `days`: the day of each entry, so
    that "two on Monday" can be checked as well as "seven in all"."""
    n, text, shown = len(lines), "", 0
    for line in lines:
        if len(text) + len(line) > MOST_CHARS:
            break
        text, shown = f"{text}\n- {line}", shown + 1
    # An empty list says so in a sentence: a model that has to judge "nothing tomorrow" by "no events." alone says no.
    head = f"{title}: {counted(n, *unit)}{' and more' if more else ''}." + ("" if n else f" There is nothing {where}.")
    left = f"\n{n - shown} more are not shown here." if shown < n else ""
    counts = [] if more else sorted({n, *Counter(days).values()})
    return passage(kind, source, title, title, f"{head}{text}{left}", **ref) | {"counts": counts, "answer": _answer(lines, unit, where, more)}


def _answer(lines: Sequence[str], unit: tuple[str, str], where: str, more: bool) -> str:
    """The list as an answer, when the list is all that was asked. Every line cites it, and no model wrote a word of it."""
    if not lines:
        return f"There is nothing {where} [1]."
    left = len(lines) - MOST_ANSWERED
    rows = [f"- {_flat(line)} [1]" for line in lines[:MOST_ANSWERED]] + ([f"- and {left} more [1]"] if left > 0 else [])
    return f"You have {'at least ' if more else ''}{counted(len(lines), *unit)} {where} [1].\n\n" + "\n".join(rows)


def _flat(line: str) -> str:
    """A title is text from outside: nothing in it is a citation or a mark of layout."""
    return " ".join(line.translate(str.maketrans({"[": "(", "]": ")", "|": "/", "*": "", "`": "", "$": "\\$"})).split())
