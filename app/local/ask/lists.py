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


def listed(kind: str, source: str, title: str, lines: Sequence[str], unit: tuple[str, str], *, days: Iterable[date] = (), more: bool = False, **ref) -> dict:
    """`days`: the day of each entry, so that "two on Monday" can be checked as well as "seven in all"."""
    n, text, shown = len(lines), "", 0
    for line in lines:
        if len(text) + len(line) > MOST_CHARS:
            break
        text, shown = f"{text}\n- {line}", shown + 1
    head = f"{title}: {counted(n, *unit)}{' and more' if more else ''}."
    left = f"\n{n - shown} more are not shown here." if shown < n else ""
    counts = [] if more else sorted({n, *Counter(days).values()})
    return passage(kind, source, title, title, f"{head}{text}{left}", **ref) | {"counts": counts}
