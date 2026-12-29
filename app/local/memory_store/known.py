"""The page "What Vox knows about you": what is remembered about the person and their household, under headings, to read as
a whole (docs/tools/memory.md).

Code puts it together from the rows each time and no model writes any of it, so what was forgotten is never still in it. An
item goes under one heading by the first rule that fits its words. A rule that is wrong puts a true sentence under the
wrong heading and does nothing else.

What a project remembers is never here: the page says which projects have a memory of their own.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.local.memory_store import records as r
from app.local.memory_store.recall import to_the_person
from app.local.memory_store.store import MemoryStore, _rows

YOU, PEOPLE, WORK, PREFERENCES, HOUSEHOLD, OTHER = "you", "people", "work", "preferences", "household", "other"
TITLES = {YOU: "You", PEOPLE: "Your people", WORK: "Your work", PREFERENCES: "Your preferences", HOUSEHOLD: "Your household", OTHER: "Other"}
WAITING = "Waiting for your word"
MOST = 500                      # items the page is made of, the newest. Older ones are in the list of everything
NEW = timedelta(days=7)


def _words(text: str) -> str:
    return "|".join(text.split())


_PERSON = _words("sisters? brothers? mother father mum mom dad parents? sons? daughters? child children kids? baby wife husband partner boyfriend girlfriend"
                 " fiancee? uncle aunt cousins? nephews? nieces? grandmother grandfather grandma grandpa grandparents? grandson granddaughter friends?"
                 " neighbou?rs? boss manager colleagues? mentor doctor dentist therapist teacher coach landlord plumber electrician nanny babysitter family")
_JOB = _words("work works working job jobs career office company employer salary interviews? clients? customers? business team role promotion resume cv shift"
              " meetings? projects? deadlines? profession engineer nurse")
_HOME = _words("home house apartment flat kitchen bedroom bathroom garage garden basement attic car bike dog dogs cat cats pet pets hamster rabbit bins? rubbish"
               " rent mortgage wifi boiler heating keys? plants? fridge")
_LIKES = (r"prefer|prefers|like|likes|love|loves|hate|hates|dislike|dislikes|enjoy|enjoys|favou?rite|rather|always|never|can't stand|cannot stand|don't (?:like|want|eat|drink)"
          r"|do not (?:like|want|eat|drink)|avoid")

_OWN = r"^(?:i|i'm|i've|i'd|we|my|our|me)\b"
# In this order. "My sister prefers tea" is about a person, "I prefer tea with my sister" is a preference.
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((group, re.compile(pattern, re.IGNORECASE)) for group, pattern in (
    (PEOPLE, rf"^(?:(?:my|our) (?:[\w'-]+ ){{0,2}}?(?:{_PERSON})\b|[\w' -]{{2,40}} is (?:my|our) (?:[\w'-]+ ){{0,2}}?(?:{_PERSON})\b)"),
    (PREFERENCES, rf"{_OWN}(?: [\w'-]+){{0,4}}? (?:{_LIKES})\b|^(?:i|we) (?:{_LIKES})\b|^(?:always|never|do not|don't|please)\b|\bfavou?rite\b"),
    (HOUSEHOLD, rf"^(?:my|our|the) (?:[\w'-]+ ){{0,2}}?(?:{_HOME})\b"),
    (WORK, rf"\b(?:{_JOB})\b"),
    (PEOPLE, rf"\b(?:{_PERSON})\b"),
    (HOUSEHOLD, rf"\b(?:{_HOME})\b|\bwe (?:have|own|keep)\b"),
    (YOU, _OWN),
))


def group_of(item: r.Item) -> str:
    """The heading of an item. What is kept for the household is about the household, whatever its words are."""
    if item.scope == r.TENANT:
        return HOUSEHOLD
    said = " ".join(item.content.replace("’", "'").split())
    return next((group for group, rule in _RULES if rule.search(said)), OTHER)


def confirmed(item: r.Item) -> bool:
    """The person wrote it, said it or said yes to it. Anything else is shown as not confirmed."""
    return item.trust in (r.OWNER_ASSERTED, r.USER_STATED)


def asks(item: r.Item) -> str | None:
    """A proposal as the question it is; None for every other item. The words are the person's, said back to them."""
    if item.state != r.QUARANTINED or item.source_kind != r.SOURCE_SESSION:
        return None
    text = to_the_person(item.content)
    if re.match(r"(?:i|my|our|we)\b", item.content, re.IGNORECASE):
        return f"You said {text[0].lower()}{text[1:]}. Keep it?"
    return f"You said: {text}. Keep it?"


@dataclass(frozen=True)
class Page:
    at: datetime
    groups: dict[str, list[r.Item]]             # by heading, each the newest first; only what is in use
    new: list[r.Item]                           # of this week. Empty when nothing on the page is older
    waiting: list[r.Item]                       # nothing uses one of these before the person's yes
    projects: list[tuple[str, str, int]] = field(default_factory=list)      # (id, name, items) of those with a memory of their own
    more: bool = False

    @property
    def items(self) -> list[r.Item]:
        return [*self.waiting, *(i for items in self.groups.values() for i in items)]


def page_of(items: Sequence[r.Item], now: datetime, projects: Sequence[tuple[str, str, int]] = (), *, more: bool = False) -> Page:
    groups: dict[str, list[r.Item]] = {group: [] for group in TITLES}
    used = [i for i in items if i.state == r.ACTIVE]
    for item in used:
        groups[group_of(item)].append(item)
    new = [i for i in used if now - i.created_at < NEW]
    return Page(now, groups, new if len(new) < len(used) else [], [i for i in items if i.state in (r.QUARANTINED, r.CONFLICT)], list(projects), more)


def _source(item: r.Item) -> str:
    if not confirmed(item):
        return "not confirmed by you"
    if item.source_kind == r.OWNER:
        return "you wrote it"
    return "you told Vox" if item.source_kind == r.SOURCE_TURN else "you confirmed it"


def as_text(page: Page, zone) -> str:
    """The page as a file of plain text. What waits is in it under its own heading, so that nobody takes it for known."""
    def lines(items: Sequence[r.Item], *, waits: bool = False) -> list[str]:
        return [f"- {' '.join(i.content.split())} ({'not used until you say yes' if waits else _source(i)}, {_day(i.created_at.astimezone(zone))})" for i in items]

    out = ["What Vox knows about you", _day(page.at.astimezone(zone)), ""]
    for group, items in page.groups.items():
        if items:
            out += [TITLES[group], *lines(items), ""]
    if page.waiting:
        out += [WAITING, *lines(page.waiting, waits=True), ""]
    if not page.items:
        out += ["Nothing yet.", ""]
    if page.projects:
        n = len(page.projects)
        out += [f"{n} {'project has' if n == 1 else 'projects have'} a memory of {'its' if n == 1 else 'their'} own, which is not in this file.", ""]
    if page.more:
        out += [f"This file holds the newest {MOST}. The rest is in the app under Memory.", ""]
    return "\n".join(out)


def _day(at: datetime) -> str:
    return f"{at.day} {at:%B %Y}"


class Known(MemoryStore):
    async def page(self) -> Page:
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            # Episodes and routines are the agents' own business and are in the list of everything.
            found = await self._select(
                conn, "deleted_at IS NULL AND scope IN ('person', 'tenant') AND state <> 'superseded'"
                      " AND (state <> 'active' OR type IN ('semantic', 'pinned_profile'))", {"limit": MOST + 1})
            projects = await _rows(
                conn, "SELECT p.id, p.name, count(*) FROM memory_items m JOIN projects p ON p.id = m.project_id"
                      " WHERE m.scope = 'project' AND m.deleted_at IS NULL AND m.state <> 'superseded' AND p.archived_at IS NULL"
                      " GROUP BY 1, 2 ORDER BY lower(p.name), 1")
            await self._event(conn, r.OWNER, "read", [i.id for i in found[:MOST]], now)
        return page_of(found[:MOST], now, projects, more=len(found) > MOST)
