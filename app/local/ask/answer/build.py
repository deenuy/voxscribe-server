"""From the evidence of one question to the blocks that the app draws (VOX-ANS-002). No model is asked, so it costs no time and invents nothing.

    blocks(...)         what is shown: a summary, then the lists and the calendar that were read, the most urgent first
    day(...)            the text of a day's overview, with its sources, for `answer`
    follow_ups(...)     what one may want to ask next, where code knows it

A place in the evidence that is a list has its records beside its text (lists.py `items`). Every entry of a block names the record it was made from, and
`check.py` holds it against them.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from datetime import date, datetime, time, timedelta

from app.local.answer_blocks import (
    Abstain,
    Agenda,
    Event,
    FollowUp,
    FreeSlots,
    ListBlock,
    ListItem,
    Markdown,
    Slot,
    Source,
    Summary,
)
from app.local.ask import rules
from app.local.ask.answer.check import checked
from app.local.ask.lists import MOST_ANSWERED, counted, flat, when

SOON = timedelta(hours=2)
HOURS = (time(9), time(18))         # when a free slot is looked for
SHORTEST = timedelta(minutes=30)
MOST_DAYS = 7
MOST_BESIDE = 6                 # entries of a list under an answer that a model wrote
CALENDAR = "calendar"
_LISTS = {"reminders": "Reminders", "apple_reminders": "Apple Reminders", "todos": "To-dos", "promises": "Promises"}
_ONE = {"reminders": ("reminder", "reminders"), "apple_reminders": ("reminder in Apple Reminders", "reminders in Apple Reminders"), "todos": ("to-do", "to-dos"), "promises": ("promise due", "promises due")}
_REFS = re.compile(r"\s*\[\d+(?:,\s*\d+)*\]")


def _at(value: str) -> datetime | None:
    """The instant of a record, or None for a day without a time."""
    return datetime.fromisoformat(value) if "T" in value else None


def _day(value: str) -> date:
    return date.fromisoformat(value[:10])


def _source(place: dict, item: dict | None = None) -> Source:
    return Source(domain=CALENDAR if place["kind"] == CALENDAR else place["kind"], tool=place["source"], itemId=(item or {}).get("id"))


# ── the calendar ─────────────────────────────────────────────────────────────


def agenda(place: dict, now: datetime) -> Agenda:
    items = place["items"]
    timed = [(i, _at(i["start"]), _at(i["end"])) for i in items if not i["allDay"]]
    over = {id(a) for a, a1, a2 in timed for b, b1, b2 in timed if a is not b and a1 < b2 and b1 < a2}
    return Agenda(title=f"Calendar {place['ref']['words']}", timeZone=str(now.tzinfo), more=place["more"], source=_source(place), items=[
        Event(title=flat(i["title"]), start=i["start"], end=i["end"], allDay=i["allDay"], calendar=i["calendar"], conflict=id(i) in over,
              soon=not i["allDay"] and timedelta(0) <= _at(i["start"]) - now <= SOON, source=_source(place, i)) for i in items])


def wants_free(question: str) -> bool:
    return re.search(r"\b(?:free|available|availability|open slots?|gaps?)\b", question, re.I) is not None


def free(place: dict, now: datetime) -> FreeSlots:
    """The stretches between nine and six in which nothing stands. An all-day entry is often a birthday, so it takes no time away and stands in the agenda."""
    begins, ends = datetime.fromisoformat(place["ref"]["start"]).astimezone(now.tzinfo), datetime.fromisoformat(place["ref"]["end"]).astimezone(now.tzinfo)
    taken = sorted((_at(i["start"]), _at(i["end"])) for i in place["items"] if not i["allDay"])
    slots, day = [], begins.date()
    for _ in range(MOST_DAYS):
        at, close = max(datetime.combine(day, HOURS[0], now.tzinfo), begins, now), min(datetime.combine(day, HOURS[1], now.tzinfo), ends)
        for a, b in taken:
            if b <= at or a >= close:
                continue
            if a - at >= SHORTEST:
                slots.append(Slot(start=at.isoformat(), end=a.isoformat()))
            at = max(at, b)
        if close - at >= SHORTEST:
            slots.append(Slot(start=at.isoformat(), end=close.isoformat()))
        day += timedelta(days=1)
        if datetime.combine(day, time(0), now.tzinfo) >= ends:
            break
    return FreeSlots(title=f"Free {place['ref']['words']}", timeZone=str(now.tzinfo), within="9:00 and 18:00", items=slots, source=_source(place))


def _free_in_words(slots: FreeSlots, now: datetime) -> str:
    words = slots.title.removeprefix("Free ")
    if not slots.items:
        return f"Between 9:00 and 18:00 you have no half hour free {words}."
    days = {_day(s.start) for s in slots.items}
    if len(days) > 1:
        return f"You have {counted(len(slots.items), 'free stretch', 'free stretches')} between 9:00 and 18:00 {words}."
    said = [f"{_at(s.start):%-H:%M} to {_at(s.end):%-H:%M}" for s in slots.items]
    return f"You are free {words} from {', '.join(said[:-1])}{' and ' if len(said) > 1 else ''}{said[-1]}."


def _found_in_words(place: dict, now: datetime) -> str:
    """The entry that was looked for by its name, the next one of several."""
    first, more = place["items"][0], len(place["items"]) - 1
    at = when(_at(first["start"]) or _day(first["start"]), now.tzinfo)
    later = "" if not more else f" There {'is' if more == 1 else 'are'} {counted(more, 'more', 'more')} in the next three months."
    return f"{flat(first['title'])} is on {at}.{later}"


# ── lists ────────────────────────────────────────────────────────────────────


def _overdue(due: str | None, now: datetime) -> bool:
    return due is not None and ((at := _at(due)) is not None and at < now or at is None and _day(due) < now.date())


def a_list(place: dict, now: datetime, until: date | None = None) -> ListBlock:
    """`until`: only what is due by then. What has no day is left out, because it belongs to no day."""
    anyway = place["kind"] == "todos"           # what a to-do app calls today is today, also without a date
    items = [i for i in place["items"] if until is None or anyway or i["due"] and _day(i["due"]) <= until]
    if until:                       # for a day: what is late first, then by its time, and what has no name last
        items = sorted(items, key=lambda i: (not _overdue(i["due"], now), i.get("unnamed", False), i["due"] or "9999"))
    return ListBlock(title=_LISTS[place["kind"]], of=place["kind"], more=place["more"] and until is None, source=_source(place),
                     items=[ListItem(title=flat(i["title"]), due=i["due"], overdue=_overdue(i["due"], now), note=i.get("note") or None, source=_source(place, i)) for i in items])


# ── a day ────────────────────────────────────────────────────────────────────


def _parts_of_day(evidence: Sequence[dict], day_: date, now: datetime) -> Iterator[tuple[int, dict, object]]:
    """(its number, the place, its block) of each list that belongs to this day."""
    for n, place in enumerate(evidence, 1):
        if place["kind"] == CALENDAR:
            yield n, place, agenda(place, now)
        elif place["kind"] in _LISTS:
            yield n, place, a_list(place, now, day_)


def day(evidence: Sequence[dict], question: str, now: datetime) -> str:
    """What the overview says in words. Code counts, and names the next event."""
    words = rules.day(question) or "today"
    day_ = now.date() + timedelta(days=words == "tomorrow")
    out = []
    for n, _place, block in _parts_of_day(evidence, day_, now):
        if isinstance(block, Agenda):
            out.append(_calendar_in_words(block, words, now) + f" [{n}]")
        elif block.items:
            out.append(f"{_list_in_words(block)} [{n}]")
    said = " ".join(f"{_REFS.sub('', x)}{''.join(_REFS.findall(x))}." for x in out) or f"Nothing is planned {words}."
    # The text has the entries as well: it is all that a client without blocks can show.
    rows = [f"- {line} [{n}]" for n, _place, block in _parts_of_day(evidence, day_, now) for line in _lines(block, now)]
    return "\n\n".join([said, "\n".join(rows)]) if rows else said


def _lines(block, now: datetime) -> list[str]:
    if isinstance(block, Agenda):
        return [f"{'all day' if i.allDay else f'{_at(i.start):%H:%M} to {_at(i.end):%H:%M}'}: {i.title}" for i in block.items[:MOST_ANSWERED]]
    return [f"{i.title}{'' if i.due is None else f', {when(_at(i.due) or _day(i.due), now.tzinfo)}'}" for i in block.items[:MOST_ANSWERED]]


def _calendar_in_words(block: Agenda, words: str, now: datetime) -> str:
    if not block.items:
        return f"Nothing is on your calendar {words}"
    said = f"You have {counted(len(block.items), 'event', 'events')} {words}"
    ahead = [i for i in block.items if not i.allDay and _at(i.start) >= now]
    if ahead:
        i, at = ahead[0], _at(ahead[0].start)
        left = int((at - now).total_seconds() // 60)
        said += f", {'next' if words == 'today' else 'first'} \"{i.title}\" at {at:%-H:%M}{f', in {left} minutes' if i.soon else ''}"
    if both := sum(i.conflict for i in block.items):
        said += f", and {counted(both, 'overlaps', 'of them overlap')}"
    return said


def _list_in_words(block: ListBlock) -> str:
    """How many there are and how many are late. Their names stand in the list under it."""
    n, late = len(block.items), sum(i.overdue for i in block.items)
    said = _first_up(counted(n, *_ONE[block.of]))
    if late == n:
        return f"{said} {'is' if n == 1 else 'are'} late"
    return f"{said}{f', {_number(late)} late' if late else ''}"


def _number(n: int) -> str:
    return counted(n, "", "").strip()


def _first_up(words: str) -> str:
    return words[:1].upper() + words[1:]


# ── the whole answer ─────────────────────────────────────────────────────────


def _urgent(block, now: datetime) -> tuple[int, int]:
    """What begins within two hours or is late comes first; otherwise the calendar, then the lists as they were read."""
    soon = isinstance(block, Agenda) and any(i.soon for i in block.items)
    late = isinstance(block, ListBlock) and any(i.overdue for i in block.items)
    return (0 if soon else 1 if late else 2, 0 if isinstance(block, Agenda | FreeSlots) else 1)


def blocks(*, question: str, answer: str, evidence: Sequence[dict], checks: dict, notices: Sequence, now: datetime) -> list:
    """Nothing, when the answer is only text: then the text is shown."""
    away = [Abstain(reason=n.text, missing=n.name, tool=n.tool) for n in notices if n.name or n.code == "only_reads"]
    if not checks["answered"]:
        return away
    lists = [(n, p) for n, p in enumerate(evidence, 1) if "items" in p]
    if not lists:
        return []
    if rules.day(question):
        found = [b for _, _, b in _parts_of_day(evidence, now.date() + timedelta(days=rules.day(question) == "tomorrow"), now) if isinstance(b, Agenda) or b.items]
        out = [Summary(text=_REFS.sub("", answer.split("\n", 1)[0])), *sorted(found, key=lambda b: _urgent(b, now))]
    elif checks.get("byCode"):
        place = lists[0][1]
        shown = agenda(place, now) if place["kind"] == CALENDAR else a_list(place, now)
        gaps = free(place, now) if place["kind"] == CALENDAR and wants_free(question) and not place["ref"].get("asked") else None
        head = _free_in_words(gaps, now) if gaps else _found_in_words(place, now) if place["ref"].get("named") and place["items"] else _REFS.sub("", answer.split("\n", 1)[0])
        out = [Summary(text=head), *([gaps] if gaps else []), *([shown] if shown.items else [])]
    else:                           # a model wrote the answer; the lists that it cites stand under it
        cited = {int(n) for found in re.findall(r"\[(\d+(?:,\s*\d+)*)\]", answer) for n in found.split(",")}
        under = [agenda(p, now) if p["kind"] == CALENDAR else a_list(p, now) for n, p in lists if n in cited]
        out = [Markdown(text=answer), *(b for b in under if 0 < len(b.items) <= MOST_BESIDE)]      # a long one is noise beside an answer, and its source opens it
        if len(out) == 1:
            return away and [out[0], *away]
    return checked([*out, *away], evidence)


def kept(rows: list[dict], checks: dict) -> list[dict]:
    """What of the blocks is stored with the conversation: no more than its text holds. An answer that code wrote names the first entries of its list, so those stay; under
    an answer of a model stand records that it did not name, and they are shown once and read again when they are opened."""
    if not checks.get("byCode"):
        return []
    return [r | {"items": r["items"][:MOST_ANSWERED], "more": r.get("more", False) or len(r["items"]) > MOST_ANSWERED} if "items" in r and "more" in r else r for r in rows]


def follow_ups(question: str, evidence: Sequence[dict], checks: dict) -> list[FollowUp]:
    """At most three, and only where code knows what lies beside the answer."""
    if not checks.get("byCode") or not evidence or not (kinds := {p["kind"] for p in evidence if "items" in p}):
        return []
    said, out = question.casefold(), []
    if CALENDAR in kinds:
        if "tomorrow" not in said:
            out.append(FollowUp(label="What is on tomorrow?", query="What is on my calendar tomorrow?"))
        if not wants_free(question):
            out.append(FollowUp(label=f"When am I free {'tomorrow' if 'tomorrow' in said else 'today'}?", query=f"When am I free {'tomorrow' if 'tomorrow' in said else 'today'}?"))
        if "week" not in said:
            out.append(FollowUp(label="Show the whole week", query="What is on my calendar this week?"))
    elif "promises" not in kinds:
        out.append(FollowUp(label="What does my day look like?", query="What does my day look like?"))
    return out[:3]


def asked_next(questions: Sequence[str]) -> list[FollowUp]:
    """Those that a model suggested, with a label that fits a button."""
    return [FollowUp(label=q if len(q) <= 60 else f"{q[:57].rsplit(' ', 1)[0].rstrip(' ,')}...", query=q) for q in questions[:3]]


__all__ = ["agenda", "a_list", "asked_next", "blocks", "day", "follow_ups", "free", "kept", "wants_free"]
