"""The person's calendar on the engine's own Mac. The model gives words such as "next week"; code makes the days."""
import re
from datetime import UTC, date, datetime, timedelta

from app.local.ask import rules
from app.local.ask.lists import iso, listed, when
from app.local.ask.tools.base import Call, Found, Look, Tool, Unavailable, through_the_runtime
from app.local.tools import apple, builtin
from app.local.voice.apple_dialog import question_range
from app.local.voice.spoken_time import DayRange

AHEAD_DAYS = 30
_UNIT = ("event", "events")


_NEXT = re.compile(r"\b(?:next|coming|following)\s+(\d{1,2}|two|three|four|five|six|seven|eight|nine|ten|fourteen|couple of|few)\s+(day|week|month)s\b", re.I)
_MANY = {w: n for n, w in enumerate("two three four five six seven eight nine ten".split(), 2)} | {"fourteen": 14, "couple of": 2, "few": 3}
MOST_DAYS = 92


def _stretch(words: str, now: datetime) -> DayRange | None:
    """"The next two weeks": from now on, so many days."""
    m = _NEXT.search(words)
    if m is None:
        return None
    n = int(m[1]) if m[1].isdigit() else _MANY[m[1].lower()]
    days = min(n * {"day": 1, "week": 7, "month": 30}[m[2].lower()], MOST_DAYS)
    end = datetime.combine(now.date() + timedelta(days=days + 1), datetime.min.time(), now.tzinfo)
    return DayRange(now, end, f"in the next {m[1].lower()} {m[2].lower()}s", (0, 0))


def _days(look: Look, *said: str) -> DayRange:
    """The days that the words name, those of the call before those of the question. The next month when nothing names any."""
    for words in filter(None, said):
        if (ahead := _stretch(words, look.now)) is not None:
            return ahead
        found = question_range(words, now=look.now, tz=look.now.tzinfo)
        if found is None:                                   # it names a stretch that no rule here reads
            continue
        if found.words != "today" or "today" in words.lower():
            return found
    if all(question_range(w, now=look.now, tz=look.now.tzinfo) is None for w in filter(None, said)):
        raise Unavailable("time_not_read")
    return DayRange(look.now, look.now + timedelta(days=AHEAD_DAYS), f"in the next {AHEAD_DAYS} days", (0, 0))


async def _read(look: Look, start: datetime, end: datetime, words: str, named: list[str] | None = None) -> dict:
    args = {"start": start.astimezone(UTC).isoformat(), "end": end.astimezone(UTC).isoformat()}
    outcome = await through_the_runtime(look, builtin.APPLE_EVENTS, args, apple.executor(look.app, builtin.APPLE_EVENTS))
    tz, lines, days = look.now.tzinfo, [], []
    events = [e for e in outcome.items if named is None or _named(e, named)]
    said = f" {' '.join(named)}" if named else ""
    one_day = (end - timedelta(microseconds=1)).astimezone(tz).date() == start.astimezone(tz).date()    # the question said which
    for e in events:
        begins = e.start.astimezone(tz).date() if isinstance(e.start, datetime) else e.start
        days.append(max(begins, start.astimezone(tz).date()))
        lines.append(f"{_at(e, tz) if one_day else f'{when(e.start, tz)}{_until(e, tz)}'}: {e.title or 'an entry without a title'} ({e.calendar})")
    return listed("calendar", TOOL.source, f"Calendar {words}", lines, _UNIT, some=f"You have {{count}} for \"{said.strip()}\" on your calendar {words}." if named else f"You have {{count}} on your calendar {words}.",
                  none=f"I found no{said} on your calendar {words}." if named else f"There is nothing on your calendar {words}.", days=days, more=outcome.result["more"],
                  items=[{"id": e.id, "title": e.title or "an entry without a title", "start": iso(e.start, tz), "end": iso(e.end, tz), "allDay": e.all_day, "calendar": e.calendar} for e in events],
                  toolId=TOOL.source, start=start.isoformat(), end=end.isoformat(), words=words, named=named)


def _at(e: apple.Event, tz) -> str:
    if e.all_day:
        return "all day"
    begins, ends = e.start.astimezone(tz), e.end.astimezone(tz)
    if begins.date() != ends.date() and ends - begins > timedelta(hours=12):        # it goes on into another day, so the day is told
        return f"{when(e.start, tz)} to {when(e.end, tz)}"
    return f"{begins:%H:%M}" + (f" to {ends:%H:%M}" if ends != begins else "")


def _until(e: apple.Event, tz) -> str:
    if not e.all_day:
        return f" to {e.end.astimezone(tz):%H:%M}" if e.end != e.start else ""
    last: date = e.end - timedelta(days=1)
    return ", all day" if last <= e.start else f" to {when(last, tz)}, all day"


def _named(e: apple.Event, words: list[str]) -> bool:
    """Whether every word that was said stands in the title, also as its beginning: "review" finds "Reviews"."""
    title = re.findall(r"[\w:']+", (e.title or "").lower())
    return all(any(t.startswith(w.rstrip("s")) for t in title) for w in words)


async def run(c: Call, look: Look) -> Found:
    if (words := rules.find(look.question)) is not None:
        end = datetime.combine(look.now.date() + timedelta(days=MOST_DAYS), datetime.min.time(), look.now.tzinfo)
        place = await _read(look, look.now, end, "in the next three months", words)
        return [place], place["text"].splitlines()[0]
    found = _days(look, c.query, look.question)
    place = await _read(look, found.start, found.end, found.words)
    return [place], place["text"].splitlines()[0]


async def again(look: Look, ref: dict) -> str:
    return (await _read(look, datetime.fromisoformat(ref["start"]), datetime.fromisoformat(ref["end"]), ref["words"], ref.get("named")))["full"]


TOOL = Tool("read_calendar", "read the events of the person's calendar. Put the time in query in the person's words, such as 'next week' or 'on Friday'", run,
            "apple-calendar-and-reminders", "Looking in your calendar", (builtin.APPLE_EVENTS,), part="Apple Calendar")
