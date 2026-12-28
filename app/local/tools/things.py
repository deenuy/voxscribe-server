"""The to-do app Things, on the person's own Mac (VOX-TLS-029).

Things runs only on a Mac, and offers its lists to other programs there through its own MCP server. The desktop app talks
to it and answers the engine over the line in devices/link.py. These are the only things the engine can ask for:

    status                              what the Mac says of Things, without opening a list
    list     {list} or {project}        the open to-dos of one list
    find     {text}                     open to-dos whose title has these words
    add      {title, on?, key}          one new to-do, after a yes. The same key never makes a second one

It cannot change, complete or delete anything. Notes, checklists and ids stay on the Mac. What comes back is checked
here again: a title is text from outside, one bounded line.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from app.local.devices.link import LinkFailed, links_of
from app.local.tools import builtin
from app.local.tools.apple import BAD_ANSWER, clean
from app.local.tools.runtime import Execute, ToolFailed, ToolResult

SERVICE = "things"
MOST = 300                      # entries in one answer
NO_SUCH_LIST = "no_such_list"
LISTS = ("today", "tomorrow", "upcoming", "anytime", "someday", "inbox", "deadlines", "repeating")
_UNITS = {"day", "week", "month", "year"}
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)


@dataclass(frozen=True)
class Todo:
    title: str
    when: date | None           # the day it is planned for
    deadline: date | None
    project: str | None
    tags: tuple[str, ...]
    every: tuple[int, str] | None    # (1, "month") for one that repeats


def _day(value: Any) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _DATE.match(value):
        return None             # "anytime", "someday", "evening"
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ToolFailed(BAD_ANSWER) from None


def _todo(row: Any) -> Todo:
    if not isinstance(row, Mapping) or not isinstance(row.get("title", ""), str):
        raise ToolFailed(BAD_ANSWER)
    tags, every = row.get("tags") or [], row.get("every")
    if not isinstance(tags, list) or every is not None and not (
            isinstance(every, list) and len(every) == 2 and type(every[0]) is int and 0 < every[0] < 1000 and every[1] in _UNITS):
        raise ToolFailed(BAD_ANSWER)
    project = row.get("project")
    return Todo(clean(row.get("title", "")), _day(row.get("when")), _day(row.get("deadline")), clean(project) or None if project else None,
                tuple(clean(t) for t in tags[:10]), (every[0], every[1]) if every else None)


def _rows(result: Any) -> tuple[list[Todo], bool]:
    if not isinstance(result, Mapping) or not isinstance(result.get("items"), list) or not isinstance(result.get("more"), bool):
        raise ToolFailed(BAD_ANSWER)
    rows = result["items"]
    return [_todo(r) for r in rows[:MOST]], result["more"] or len(rows) > MOST


def problem(app) -> str | None:
    """Why Things cannot be used now, or None. Told by the Mac when it last asked; nothing is sent."""
    state, _name = links_of(app).state(SERVICE)
    return None if state == "ready" else state


def _line(t: Todo) -> str:
    more = [f"for {t.when}" if t.when else "", f"due {t.deadline}" if t.deadline else "", t.project or "", ", ".join(t.tags)]
    return " | ".join([t.title or "no title", *filter(None, more)])


def executor(app, name: str, *, key: str | None = None) -> Execute:
    """What app/local/tools/runtime.py runs for one of the `things.*` records."""
    async def ask(op: str, sent: dict, *, writes: bool = False) -> Any:
        try:
            return await links_of(app).ask(SERVICE, op, sent, writes=writes)
        except LinkFailed as exc:
            raise ToolFailed(exc.code) from None

    async def read(op: str, sent: dict) -> ToolResult:
        found, more = _rows(await ask(op, sent))
        text = "\n".join(map(_line, found))
        return ToolResult(fields={"text": text[:builtin.MAX_RESULT_CHARS], "result_count": len(found), "more": more}, items=tuple(found))

    async def run(args: dict) -> ToolResult:
        if name == builtin.THINGS_LIST:
            return await read("list", {"project": args["project"]} if "project" in args else {"list": args["list"]})
        if name == builtin.THINGS_FIND:
            return await read("find", {"text": args["query"]})
        made = await ask("add", {"title": args["title"], "key": key, **({"on": args["on"]} if "on" in args else {})}, writes=True)
        if not isinstance(made, Mapping) or made.get("added") is not True:
            raise ToolFailed("outcome_unknown")
        return ToolResult(fields={"added": True}, ref=key)

    if name == builtin.THINGS_ADD and not key:
        raise ValueError("a write needs its idempotency key")
    return run


# ── prices in titles: "Spotify - $12.42" ─────────────────────────────────────

_PRICE = re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+|\d{1,6})(\.\d{1,2})?(?!\d)|\s[-–:]\s*(\d{1,3}(?:,\d{3})+|\d{1,6})(\.\d{2})\s*$")


def price(title: str) -> Decimal | None:
    """The amount a title ends or names, when there is exactly one."""
    found = _PRICE.findall(title)
    if len(found) != 1:
        return None
    whole, part, bare, cents = found[0]
    return Decimal((whole or bare).replace(",", "") + (part or cents or ""))


def costs(todos: list[Todo]) -> tuple[dict[tuple[int, str] | None, Decimal], int, int]:
    """(the sum for each rhythm, how many have a price, how many there are). A to-do that repeats is in a project twice: as
    itself and as its copy for now. The copy is not counted."""
    repeating = {t.title for t in todos if t.every}
    once = {(t.title, t.every): t for t in todos if t.every or t.title not in repeating}
    sums: dict[tuple[int, str] | None, Decimal] = {}
    priced = 0
    for t in once.values():
        if (amount := price(t.title)) is not None:
            sums[t.every] = sums.get(t.every, Decimal(0)) + amount
            priced += 1
    return sums, priced, len(once)
