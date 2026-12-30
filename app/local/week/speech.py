"""What is said of a week, a day or the free time, filled from the tool's answer and from nothing else
(VOX-ANS-008, item 8: the whole, the busiest day, at most two things and one offer).

A template takes its facts from overview.build(): the counts, the day names, the times and the titles
(already through the gate). No model writes these sentences. A reply is about 50 words at most and
names at most three entries; a long one is cut from the middle, so the offer is kept last. Times are
said in words (spoken_time), never as 24-hour clock figures or symbols.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo

from app.local.voice import spoken_time as st
from app.local.week import overview
from app.local.week.ranges import AFTER, NEXT_7, NEXT_WEEK, OTHER, THIS_WEEK, Span, weekday_name

UNAVAILABLE = "I can't reach your calendar right now. Want me to try again?"
CHANGE = "I can't change that event. I can only read your calendar."
PARTIAL_HELPER = "I couldn't reach one of your calendars, so this may be incomplete."
PARTIAL_MORE = "I couldn't read all of your calendar, so this may be incomplete."
NO_TITLE = "something with no title"
MOST_WORDS = 50
MOST_NAMED = 3
TITLE_WORDS = 6

_LEAD = {NEXT_7: ("The next seven days", "look"), NEXT_WEEK: ("Next week", "looks"),
         THIS_WEEK: ("This week", "looks"), AFTER: ("The week after", "looks"), OTHER: ("That week", "looks")}
_EMPTY = {NEXT_7: "Your next seven days are completely free.", NEXT_WEEK: "Next week is completely free.",
          THIS_WEEK: "The rest of this week is completely free.", AFTER: "The week after is completely free."}


_LOOSE_END = frozenset("with and or of for to in on at the a an by from my our your & -".split())


def _short(title: str) -> str:
    """The first words of a title, for the voice. No symbol is added: a symbol is read out as a word."""
    words = (title or "").split()
    if not words:
        return NO_TITLE
    kept = words[:TITLE_WORDS]
    while len(kept) > 1 and kept[-1].casefold().strip(",:-") in _LOOSE_END:      # "Design Prep with": nothing hangs there
        kept.pop()
    return " ".join(kept).rstrip(",:-")


def _noun(count: int) -> str:
    """Entries are called things: the calendar does not say who else is in a meeting."""
    return "thing" if count == 1 else "things"


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _day_phrase(day: date, today: date) -> str:
    """"today", "tomorrow", or "on Thursday"."""
    name = weekday_name(day, today)
    return name.lower() if name in ("Today", "Tomorrow") else f"on {name}"


def _offer_day_name(day: date, today: date) -> str:
    """"today", "tomorrow", or the day's name, for the question at the end of an answer."""
    name = weekday_name(day, today)
    return name.lower() if name in ("Today", "Tomorrow") else name


def _events(read: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for day in read["days"]:
        for ev in day["events"]:
            found.setdefault(ev["event_id"], ev)
    return found


def _offer_day(read: dict, events: dict[str, dict], today: date, tz: tzinfo) -> date | None:
    """The day the one offer asks about: the day of the first clash when there is one, else the busiest day."""
    clashes = [events[i] for c in read["conflicts"] for i in c["event_ids"] if i in events]
    if clashes:
        return _moment(min(clashes, key=lambda e: _moment(e["start"]))["start"]).astimezone(tz).date()
    busiest = read["summary"]["busiest_day"]
    return date.fromisoformat(busiest) if busiest else None


def offered_day(read: dict, *, now: datetime, tz: tzinfo) -> str:
    """The name of the day that the offer at the end of week() is about, for a yes to it. Empty: nothing was offered."""
    day = _offer_day(read, _events(read), now.astimezone(tz).date(), tz) if read["status"] in ("ok", "partial") else None
    return f"{day:%A}" if day is not None else ""


def _due_line(read: dict) -> list[str]:
    """One clause for the reminders due in the span, when there are any: the count and the first title."""
    due = read.get("due") or []
    if not due:
        return []
    if len(due) == 1:
        return [f"One thing is due: {_short(due[0]['title'])}."]
    return [f"{st.number_words(len(due)).capitalize()} things are due, the first is {_short(due[0]['title'])}."]


def _trim(sentences: list[str]) -> list[str]:
    """Cut from the middle until the words fit: the first and the offer are kept."""
    kept = list(sentences)
    while sum(len(s.split()) for s in kept) > MOST_WORDS and len(kept) > 2:
        kept.pop(-2)
    return kept


def week(read: dict, span: Span, *, now: datetime, tz: tzinfo) -> list[str]:
    """The voice of a week: the overall picture, the busiest day, up to two highlights, one offer."""
    if read["status"] == "unavailable":
        return [UNAVAILABLE]
    summary = read["summary"]
    count = summary["event_count"]
    if read["status"] == "partial":
        sentences = [PARTIAL_HELPER if read["sources_missing"] else PARTIAL_MORE]
    else:
        sentences = []
    if read["status"] == "empty":
        return sentences + [_EMPTY.get(span.label, "That week is completely free.")] + _due_line(read)
    lead, verb = _LEAD.get(span.label, _LEAD[OTHER])
    sentences.append(f"{lead} {verb} {summary['load']}, with {st.number_words(count)} {_noun(count)}.")
    today = now.astimezone(tz).date()
    busiest = summary["busiest_day"]
    if busiest and count >= 2 and busiest != summary["lightest_day"]:
        sentences.append(f"{weekday_name(date.fromisoformat(busiest), today)} is your busiest.")
    sentences.extend(_due_line(read))
    named = 0
    events = _events(read)
    for note in read["highlights"]:
        if named >= 2:
            break
        sentence, used = _highlight(note, read, events, named, now=now, tz=tz)
        if sentence is not None:
            sentences.append(sentence)
            named += used
    offer = _offer_day(read, events, today, tz)
    if offer is not None:
        sentences.append(f"Want me to go through {_offer_day_name(offer, today)}?")
    return _trim(sentences)


def honest(read: dict, span: Span, *, now: datetime, tz: tzinfo) -> list[str]:
    """For "be honest, is my week too packed?": the verdict first, from the fixed limits, with the figures it rests on, and one offer. Days
    without an hour, such as a holiday, fill no week."""
    summary, today = read["summary"], now.astimezone(tz).date()
    if read["status"] in ("unavailable", "empty"):
        return week(read, span, now=now, tz=tz)
    events = _events(read)
    timed = sorted((e for e in events.values() if not e["all_day"]), key=lambda e: e["start"])
    things = f"{st.number_words(len(timed))} {_noun(len(timed))}"
    hours = max(1, round(summary["booked_hours"])) if summary["booked_hours"] else 0
    day = weekday_name(date.fromisoformat(summary["busiest_day"]), today) if summary["busiest_day"] and len(timed) >= 2 and summary["busiest_day"] != summary["lightest_day"] else ""
    said = [PARTIAL_HELPER if read["sources_missing"] else PARTIAL_MORE] if read["status"] == "partial" else []
    if not timed:
        said.append("Not at all. Nothing in it has a set time.")
    elif summary["load"] == "busy":
        said.append(f"It's a full one, with {things}{f' and {day} the heaviest' if day else ''}.")
    elif summary["load"] == "moderate":
        said.append(f"Full, but not too packed: {things}{f', with {day} the heaviest' if day else ''}.")
    else:
        said.append(f"Honestly, no. It's a light one: just {things}{f', about {st.number_words(hours)} ' + ('hour' if hours == 1 else 'hours') + ' in all' if hours else ''}.")
    clash = next((s for n in read["highlights"] if n["reason"] in ("conflict", "travel") and (s := _highlight(n, read, events, 0, now=now, tz=tz)[0])), None)
    if clash is not None:
        said.append(clash)
    elif timed:
        said.append(f"The next is {_short(timed[0]['title'])}, {st.say_moment(_moment(timed[0]['start']), now=now, tz=tz)}.")
    said.append("Want some help making room in it?" if room_offered(read) else "Want me to point out your best free stretch?")
    return said


def room_offered(read: dict) -> bool:
    """Whether there is anything to make room for. Otherwise the best free time is offered."""
    return read["status"] in ("ok", "partial") and (read["summary"]["load"] == "busy" or read["summary"]["conflict_count"] > 0)


def room(read: dict, *, now: datetime, tz: tzinfo) -> list[str]:
    """What would make room, from the calendar alone: the clash that has to go first, the fullest day, the longest free stretch."""
    today, events, said = now.astimezone(tz).date(), _events(read), []
    if (pair := next(iter(read["conflicts"]), None)) is not None and all(i in events for i in pair["event_ids"]):
        a, b = (events[i] for i in pair["event_ids"])
        said.append(f"{_short(a['title'])} and {_short(b['title'])} overlap {st.say_moment(_moment(a['start']), now=now, tz=tz)}, so one of those is the first to move.")
    if busiest := read["summary"]["busiest_day"]:
        the_day = next(d for d in read["days"] if d["date"] == busiest)
        if the_day["event_count"] > 1 and room_offered(read):
            said.append(f"{weekday_name(date.fromisoformat(busiest), today)} carries the most, with {st.number_words(the_day['event_count'])} {_noun(the_day['event_count'])}.")
    blocks = sorted(((_moment(b["end"]) - _moment(b["start"]), d["date"], b) for d in read["days"] for b in d["free_blocks"] if d["date"] != read["summary"]["busiest_day"]
                     and not any(e["all_day"] for e in d["events"]) and date.fromisoformat(d["date"]).weekday() < 5), key=lambda x: (-x[0], x[1]))      # no holiday, and no weekend
    if blocks:
        _, when, b = blocks[0]
        begins = _moment(b["start"])
        since = f"{_day_phrase(date.fromisoformat(when), today)} from {st.say_clock(begins, tz=tz)}" if begins > now + timedelta(minutes=10) else "from now"
        said.append(f"You're free {since} to {st.say_clock(_moment(b['end']), tz=tz)}, so that's where I'd put whatever can wait.")
    return said or ["There isn't much to move. Your calendar already has room."]


def _highlight(note: dict, read: dict, events: dict[str, dict], named: int, *, now: datetime,
               tz: tzinfo) -> tuple[str | None, int]:
    """One highlight, from the entry and, for a clash, the other entry it clashes with. Returns the
    sentence and how many entries it names (none is named past MOST_NAMED)."""
    ev = events.get(note["event_id"])
    if ev is None:
        return None, 0
    if note["reason"] in ("conflict", "travel"):
        pair = next((c for c in read["conflicts"] if note["event_id"] in c["event_ids"]), None)
        if pair is None:
            return None, 0
        other_id = pair["event_ids"][0] if pair["event_ids"][1] == note["event_id"] else pair["event_ids"][1]
        other = events.get(other_id)
        if other is None or named + 2 > MOST_NAMED:
            return None, 0
        if note["reason"] == "conflict":
            when = st.say_moment(_moment(ev["start"]), now=now, tz=tz)
            return (f"You have a clash {when}, with {_short(ev['title'])} and {_short(other['title'])} "
                    "at the same time."), 2
        gap = _moment(other["start"]) - _moment(ev["end"])
        after = "straight after" if gap <= timedelta(0) else f"only {st.say_duration(gap)} after"
        return (f"{_short(other['title'])} starts {after} {_short(ev['title'])}, "
                "which may not be enough time to travel."), 2
    if named + 1 > MOST_NAMED:
        return None, 0
    title = _short(ev["title"])
    if ev["all_day"]:
        return f"{title} is all day {_day_phrase(date.fromisoformat(ev['start']), now.astimezone(tz).date())}.", 1
    if ev.get("travel"):
        trip = ev["travel"]
        leave = st.say_clock(_moment(trip["leave_by"]), tz=tz)
        minutes = st.number_words(int(trip["duration_min"]))
        return (f"{title} is about {minutes} minutes from home, so leave around {leave}.", 1)
    return f"{title} is {st.say_moment(_moment(ev['start']), now=now, tz=tz)}.", 1


def day(read: dict, span: Span, *, now: datetime, tz: tzinfo) -> list[str]:
    """The voice of one day: its count, the first entry, and when the day's time ends."""
    if read["status"] == "unavailable":
        return [UNAVAILABLE]
    today = now.astimezone(tz).date()
    name = weekday_name(span.start.astimezone(tz).date(), today)
    the_day = read["days"][0] if read["days"] else {"events": [], "event_count": 0}
    sentences = [PARTIAL_HELPER] if read["status"] == "partial" else []
    if the_day["event_count"] == 0:
        return sentences + [f"{name} is completely free."]
    count = the_day["event_count"]
    sentences.append(f"{name} you have {st.number_words(count)} {_noun(count)}.")
    first = the_day["events"][0]
    if first["all_day"]:
        first_line = f"The first is {_short(first['title'])}, all day"
    else:
        first_line = f"The first is {_short(first['title'])} at {st.say_clock(_moment(first['start']), tz=tz)}"
    timed = [e for e in the_day["events"] if not e["all_day"]]
    if timed:
        last_end = max(_moment(e["end"]) for e in timed)
        if last_end.astimezone(tz).time() < overview.WORK_END:
            first_line += f", and you're free after {st.say_clock(last_end, tz=tz)}"
    sentences.append(first_line + ".")
    return sentences


def free(read: dict, span: Span, *, now: datetime, tz: tzinfo) -> list[str]:
    """The voice of "when am I free?": up to two free blocks, the first first."""
    if read["status"] == "unavailable":
        return [UNAVAILABLE]
    today = now.astimezone(tz).date()
    blocks = sorted((b["start"], b["end"], d["date"]) for d in read["days"] for b in d["free_blocks"])
    sentences = [PARTIAL_HELPER] if read["status"] == "partial" else []
    if not blocks:
        return sentences + [f"You have no free block of {st.say_duration(overview.FREE_MIN)} in your working hours."]
    for start, end, when in blocks[:2]:
        at = date.fromisoformat(when)
        sentences.append(f"You're free {_day_phrase(at, today)} from {st.say_clock(_moment(start), tz=tz)} "
                         f"to {st.say_clock(_moment(end), tz=tz)}.")
    return sentences


def changed() -> list[str]:
    """Nothing on the calendar is moved from here (M4): said plainly, and nothing more is offered."""
    return [CHANGE]


def spoken_words(sentences: list[str]) -> int:
    return sum(len(s.split()) for s in sentences)


__all__ = ["CHANGE", "MOST_NAMED", "MOST_WORDS", "PARTIAL_HELPER", "UNAVAILABLE", "changed", "day", "free",
           "spoken_words", "week"]
