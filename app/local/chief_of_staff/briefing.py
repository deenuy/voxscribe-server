"""The briefing: the day's facts as fields, the three priorities, and what is said (VOX-AGT-016 items 15 to 19).

    structured(facts, body, passes)   priorities, schedule, weather, mail, what is due, routine results, the headline
    spoken(body, now, tz, name)       under 45 seconds: greeting, shape of the day, main thing, one more, offer
    more / first                      what "tell me more" and "what's first?" answer

Pure: it reads what brief.py gathered and put together, and it is kept in the same row. Ranking is code and every
reason comes from a record: a deadline, an overlap, a promise, a task, or a priority the person wrote. Mail never
becomes a priority.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, tzinfo

from app.local.chief_of_staff import agenda, brief, context, sources, triage
from app.local.chief_of_staff.commitments import I_OWE
from app.local.voice import spoken_time as st

MOST_PRIORITIES = 3
MOST_WORDS = 110                            # under 45 seconds at 150 words a minute
MOST_LISTED = 5
_GOAL, _CONFLICT, _ABOUT = 5, 48, 18        # points; deadlines take brief.py's
_ORDINAL = ("First", "Second", "Third")
OFFER = "Want details on anything?"
_WET = ("rain", "snow", "storm", "sleet", "drizzle", "ice", "freezing", "shower")


def _clock(at: datetime, tz: tzinfo) -> str:
    return st.say_clock(at, tz=tz)


def _words(text: str, most: int = 12) -> str:
    parts = text.split()
    return text if len(parts) <= most else " ".join(parts[:most]).rstrip(" .,:;-") + " and more"


def _stop(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else text + "."


def _clean(text: str, neutral: str, passes: Callable[[str], bool], most: int = 90) -> str:
    """Words from a record or from outside, fit to be shown and said; else what kind of thing it is."""
    plain = brief.outside(text, most)
    return plain if plain and passes(_stop(plain)) else neutral


# ── priorities ───────────────────────────────────────────────────────────────


def _candidate(title: str, reason: str, ref: str | None, points: int, rank: int | None = None, origin: str = "record") -> dict:
    return {"title": brief._capital(title), "reason": reason, "ref": ref, "points": points, "rank": rank, "from": origin}


def _commitments(facts: brief.Facts, passes) -> list[dict]:
    """A promise that is late or due, one due soon, and one about a priority."""
    out = []
    for c in facts.commitments:
        mine, late = c.direction == I_OWE, c.days_late(facts.today)
        soon = c.due_on is not None and facts.today < c.due_on <= facts.today + timedelta(days=brief.SOON_DAYS)
        rank = context.priority_of(facts.context, c.what)
        if not (late > 0 or c.due_on == facts.today or soon or rank is not None):
            continue
        what = _clean(c.what, "a promise", passes, 160)
        who = _clean(c.person, "someone", passes, 60) if c.person else ""
        if mine:
            title, lead = what, f"Promised to {who}" if who else "You promised this"
        else:
            title, lead = f"Follow up on {what}", f"You are waiting for {who}" if who else "You are waiting for this"
        when = brief.due_words(c.due_on, facts.today)
        if late > 0:
            points = (brief._LATE if mine else brief._WAIT_LATE) + min(late, brief._MOST_LATE)
        elif c.due_on == facts.today:
            points = brief._DUE_TODAY if mine else brief._WAIT_LATE
        else:
            points = brief._SOON if soon else brief._LONG_WAIT
        if rank is not None and not when:
            lead = _clean(f"About your priority: {facts.context.priorities[rank]}", "About one of your priorities", passes, 140)
        points += brief._bonus(rank, context.person_named(facts.context, c.person) is not None)
        out.append(_candidate(title, ", ".join(p for p in (lead, when) if p), c.id, points, rank))
    return out


def _tasks(facts: brief.Facts, passes) -> list[dict]:
    out = []
    for t in brief.open_tasks(facts):
        late = (facts.today - t.due_on).days
        rank = context.priority_of(facts.context, t.title)
        points = (brief._LATE + min(late, brief._MOST_LATE) if late > 0 else brief._DUE_TODAY) - 2
        out.append(_candidate(_clean(t.title, "A task", passes, 160), f"A task, {brief.due_words(t.due_on, facts.today)}",
                              t.id, points + brief._bonus(rank, False), rank))
    return out


def _calendar(facts: brief.Facts, events: Sequence[triage.Event], passes) -> list[dict]:
    """Overlaps, and entries that are about something the person said matters. An overlap with such an entry in it
    is worth as much more as the entry is."""
    out = []
    for a, b in agenda.conflicts(events)[:MOST_PRIORITIES]:
        one, two = (_clean(x.title, "an event", passes, 60) for x in (a, b))
        matters = max((triage.event(facts.context, x) for x in (a, b)), key=lambda v: brief._bonus(v.rank, v.person is not None))
        found = _candidate(f"Sort out the overlap of {one} and {two}",
                           f"They overlap at {_clock(max(a.start, b.start), facts.tz)}", a.id,
                           _CONFLICT + brief._bonus(matters.rank, matters.person is not None), matters.rank, "calendar")
        out.append(found | {"clash": True})
    for e in events:
        verdict = triage.event(facts.context, e)
        if verdict.level != triage.NOW:
            continue
        clock = "all day" if e.all_day else f"at {_clock(e.start, facts.tz)}"
        why = _clean(verdict.why, "It matters to you", passes, 140)
        out.append(_candidate(_clean(e.title, "An event", passes), f"{why}, {clock}", e.id,
                              _ABOUT + brief._bonus(verdict.rank, verdict.person is not None), verdict.rank, "calendar"))
    return out


def _goals(facts: brief.Facts, passes) -> list[dict]:
    return [_candidate(_clean(text, "One of your priorities", passes, 120), "A priority you wrote down", None,
                       _GOAL + brief._PRIORITY[rank] // 10, rank, "goal")
            for rank, text in enumerate(facts.context.priorities)]


def _top(candidates: Sequence[dict]) -> list[dict]:
    """The three with the most points. A goal that something above is already about is not said again."""
    chosen: list[dict] = []
    for c in sorted(candidates, key=lambda c: (-c["points"], c["title"])):
        if c["from"] == "goal" and c["rank"] in {x["rank"] for x in chosen}:
            continue
        if c["ref"] is not None and c["ref"] in {x["ref"] for x in chosen}:
            continue
        chosen.append(c)
        if len(chosen) == MOST_PRIORITIES:
            break
    return chosen


def _public(chosen: Sequence[dict]) -> list[dict]:
    return [{k: c[k] for k in ("title", "reason", "ref")} for c in chosen]


# ── the fields ───────────────────────────────────────────────────────────────


def schedule_of(facts: brief.Facts, passes) -> dict:
    """The calendar as figures. With a calendar that was not read there is no figure, and never a nought."""
    reading = facts.readings.calendar
    found = {"state": reading.state, "count": None, "firstEvent": None, "freeBlocks": [], "conflicts": [],
             "asOf": facts.now.isoformat(), "stale": False}
    if reading.state != sources.OK:
        return found
    events = agenda.ahead(reading.items, facts.now)
    clocked = agenda.timed(events)
    found["count"] = len(clocked)
    if clocked:
        head = clocked[0]
        found["firstEvent"] = {"title": _clean(head.title, "An event", passes), "at": head.start.isoformat(), "ref": head.id}
    found["freeBlocks"] = [{"start": a.isoformat(), "end": b.isoformat(), "minutes": int((b - a).total_seconds() // 60)}
                           for a, b in agenda.free_blocks(events, facts.now, facts.today, facts.tz)]
    found["conflicts"] = [{"titles": [_clean(x.title, "An event", passes) for x in pair], "refs": [x.id for x in pair],
                           "start": max(x.start for x in pair).isoformat(), "end": min(x.end for x in pair).isoformat()}
                          for pair in agenda.conflicts(events)[:MOST_LISTED]]
    return found


def _degrees(n: int) -> str:
    return f"minus {-n}" if n < 0 else str(n)


def weather_of(reading: sources.Reading, passes) -> tuple[str | None, bool]:
    """(the sentence, whether it is worth saying before anything else). The place is not said."""
    if reading.state != sources.OK or not reading.items:
        return None, False
    found = reading.extra or {}
    try:
        day, now = found["days"][0], found.get("now")
        high, low, wet = int(day["high"]), int(day["low"]), day.get("wet") or 0
        sky = str(found.get("sky") or day["sky"])
        if now is not None:
            line = f"It's {_degrees(int(now))} degrees now, {sky}, and the high today is {_degrees(high)}."
        else:
            line = f"Today brings {sky}, between {_degrees(low)} and {_degrees(high)} degrees."
        rough = any(w in f"{sky} {day['sky']}".lower() for w in _WET) or wet >= 60 or low <= -15 or high >= 30
        if wet >= 60:
            line += f" There is a {int(wet)} percent chance of rain or snow."
    except (LookupError, TypeError, ValueError):
        line, rough = _stop(brief.outside(reading.items[0].split(" Source: ")[0], 200)), False
    return (line, rough) if line and passes(line) else (None, False)


def _mail(facts: brief.Facts, passes) -> list[dict]:
    """The mail that needs the person, as triage.py decides it. Headers only; nothing of it can be visited."""
    out = []
    for m in sorted(facts.readings.mail.items, key=lambda m: m.at, reverse=True):
        verdict = triage.mail(facts.context, m, facts.commitments)
        if verdict.level == triage.NOW:
            out.append({"ref": m.id, "sender": _clean(m.sender, "Someone", passes, 60),
                        "subject": _clean(m.subject, "a mail", passes), "why": _clean(verdict.why, "It matters", passes, 140)})
    return out[:MOST_LISTED]


def _due(facts: brief.Facts, passes) -> list[dict]:
    out = [{"ref": c.id, "kind": "commitment", "title": _clean(c.what, "A promise", passes, 160), "dueOn": c.due_on.isoformat(),
            "daysLate": max(0, c.days_late(facts.today)), "person": _clean(c.person, "Someone", passes, 60) if c.person else None}
           for c in facts.commitments if c.due_on and c.due_on <= facts.today]
    out += [{"ref": t.id, "kind": "task", "title": _clean(t.title, "A task", passes, 160), "dueOn": t.due_on.isoformat(),
             "daysLate": (facts.today - t.due_on).days, "person": None} for t in brief.open_tasks(facts)]
    return sorted(out, key=lambda x: (-x["daysLate"], x["title"]))[:20]


def _routines(facts: brief.Facts, passes) -> list[dict]:
    return [{"ref": r.routine, "title": _clean(r.title, "A routine", passes, 60), "outcome": r.outcome, "count": r.shown,
             "finds": [f for f in (brief.outside(x, 90) for x in r.finds) if f and passes(_stop(f))],
             "at": r.ended_at.isoformat()} for r in facts.readings.routines.items]


def missing_of(body: dict) -> list[str]:
    return [name for m in body["missing"] for name in m["sources"]]


def headline(body: dict, tz: tzinfo) -> str:
    plan, parts = body["schedule"], []
    if plan["count"]:
        at = datetime.fromisoformat(plan["firstEvent"]["at"])
        parts.append(f"{brief._capital(brief.count_words(plan['count'], 'event'))}, the first at {_clock(at, tz)}.")
    elif plan["count"] == 0:
        parts.append("Nothing timed in your calendar.")
    elif plan["state"] == sources.FAILED:
        parts.append("I couldn't read your calendar.")
    if body["priorities"]:
        parts.append(_stop(f"Main thing: {_words(body['priorities'][0]['title'])}"))
    return " ".join(parts) or body["sentence"] or "Your brief is ready."


def structured(facts: brief.Facts, body: dict, passes: Callable[[str], bool]) -> dict:
    """The fields that are added to the body of the day's brief."""
    events = agenda.ahead(facts.readings.calendar.items, facts.now)
    candidates = [*_commitments(facts, passes), *_tasks(facts, passes), *_calendar(facts, events, passes), *_goals(facts, passes)]
    weather, rough = weather_of(facts.readings.weather, passes)
    found = {
        "priorities": _public(_top(candidates)), "candidates": candidates, "schedule": schedule_of(facts, passes),
        "weather": weather, "roughWeather": rough, "emails": _mail(facts, passes), "due": _due(facts, passes),
        "routineResults": _routines(facts, passes), "approvals": len(facts.approvals), "held": len(facts.readings.nudges.items),
        "heldIds": [n.id for n in facts.readings.nudges.items if n.id],
        "notices": [n for n in facts.notices if passes(n)],
    }
    found["missingSources"] = missing_of(body)
    found["status"] = "partial" if found["missingSources"] else "ok"
    found["headline"] = headline(body | found, facts.tz)
    return found


def refreshed(body: dict, facts: brief.Facts, passes: Callable[[str], bool]) -> dict:
    """The body with the calendar read again (`facts` holds only it). The rest stays as it was made."""
    left: list[brief.Line] = []
    events = brief._events(facts, left)
    opening = min(events, key=lambda x: (x.at is None, x.at or facts.now), default=None)
    lines = [x for x in body["lines"] if x["kind"] != brief.EVENT]
    at = next((i for i, x in enumerate(body["lines"]) if x["kind"] == brief.EVENT),
              sum(x["kind"] == brief.NOTICE for x in lines))
    lines[at:at] = [brief._screen(x, x is opening, passes) for x in events]
    left_out = [x for x in body["leftOut"] if x["kind"] != brief.EVENT] + [brief._screen(x, False, passes) for x in left]
    gone = sum(x["kind"] == brief.EVENT for x in body["leftOut"])
    candidates = [c for c in body["candidates"] if c["from"] != "calendar"]
    candidates += _calendar(facts, agenda.ahead(facts.readings.calendar.items, facts.now), passes)
    new = body | {"lines": lines[:brief.MAX_LINES], "leftOut": left_out[:brief.MAX_LINES],
                  "leftOutCount": body["leftOutCount"] - gone + len(left), "candidates": candidates,
                  "priorities": _public(_top(candidates)), "schedule": schedule_of(facts, passes)}
    if lines:
        new["sentence"] = None
    new["headline"] = headline(new, facts.tz)
    return new


# ── what is said ─────────────────────────────────────────────────────────────


def greeting(now: datetime, tz: tzinfo, name: str) -> str:
    hour = now.astimezone(tz).hour
    part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
    return f"Good {part}, {name}." if name else f"Good {part}."


def _shape(body: dict, now: datetime, tz: tzinfo) -> str:
    """How full the day is. Nothing for a calendar that was not read: a failed one is named further on."""
    plan = body["schedule"]
    if plan["count"] is None:
        return ""
    if not plan["count"]:
        return "Nothing timed is in your calendar today."
    at = _clock(datetime.fromisoformat(plan["firstEvent"]["at"]), tz)
    many = brief.count_words(plan["count"], "event")
    if now.astimezone(tz).hour < 12:
        return f"You have {many} today, {'at' if plan['count'] == 1 else 'starting at'} {at}."
    return f"You have {many} left today, {'at' if plan['count'] == 1 else 'the first at'} {at}."


def _extra(body: dict, tz: tzinfo, skip: frozenset[str]) -> str:
    """One notable thing besides the main one."""
    plan, main = body["schedule"], next((p["title"] for p in body["priorities"][:1]), None)
    said = any(c.get("clash") and c["title"] == main for c in body["candidates"])     # an overlap is the main thing
    for clash in plan["conflicts"]:
        if not said:
            a, b = (_words(x, 6) for x in clash["titles"])
            return f"{a} and {b} overlap at {_clock(datetime.fromisoformat(clash['start']), tz)}."
    if body["weather"] and body["roughWeather"]:
        return body["weather"]
    if body["approvals"]:
        n = body["approvals"]
        return f"{brief._capital(brief.count_words(n, 'thing'))} {'waits' if n == 1 else 'wait'} for your yes."
    # What the agents finished or could not finish, else a reminder of today, where it is among the first.
    for kind in (brief.AGENTS, brief.REMINDER):
        if line := next((x["say"] for x in body["lines"] if x["kind"] == kind and x["aloud"]), None):
            return line
    if body["emails"] and brief.MAIL not in skip:
        return f"A mail from {body['emails'][0]['sender']} needs you."
    for r in body["routineResults"]:
        if r["count"]:
            return f"Your routine {r['title']} found {brief.count_words(r['count'], 'new thing')}."
    if body["weather"]:
        return body["weather"]
    if body["held"]:
        return f"I also kept {brief.count_words(body['held'], 'thing')} back for you."
    return ""


def _failed(body: dict) -> list[str]:
    return [m["text"] for m in body["missing"] if m["state"] == sources.FAILED]


def _within(parts: Sequence[str], spare: Sequence[int]) -> str:
    """The parts as one answer of at most MOST_WORDS; `spare` names those to drop first, by place."""
    kept = dict(enumerate(parts))
    for n in spare:
        if len(" ".join(kept.values()).split()) <= MOST_WORDS:
            break
        kept.pop(n, None)
    return " ".join(p for p in kept.values() if p)


def spoken(body: dict, now: datetime, tz: tzinfo, name: str, skip: frozenset[str] = frozenset()) -> str:
    hello = greeting(now, tz, name)
    real = [x for x in body["lines"] if x["kind"] != brief.WEATHER]
    if not real and not body["priorities"]:
        empty = body["sentence"] or ("" if _failed(body) else "Nothing needs you today.")
        return " ".join(p for p in (hello, empty, body["weather"] or "", *_failed(body)) if p)
    notice = _stop(body["notices"][0]) if body["notices"] else ""
    main, reason = "", ""
    if body["priorities"]:
        top = body["priorities"][0]
        main, reason = _stop(f"The main thing today: {_words(top['title'])}"), _stop(_words(top["reason"], 14))
    parts = [hello, notice, _shape(body, now, tz), main, reason, _extra(body, tz, skip), " ".join(_failed(body)), OFFER]
    return _within(parts, (4, 5, 1))


def more(body: dict, skip: frozenset[str] = frozenset()) -> str:
    """The priorities with their reasons, then what else was among the first."""
    said = [_stop(f"{_ORDINAL[n]}, {_words(p['title'])}") + " " + _stop(_words(p["reason"], 14))
            for n, p in enumerate(body["priorities"])]
    refs = {p["ref"] for p in body["priorities"]}
    said += [x["say"] for x in body["lines"]
             if x["aloud"] and x["ref"] not in refs and x["kind"] not in skip and x.get("say")]
    if not said:
        return "There is nothing more to tell."
    kept = said[:1]
    for line in said[1:]:
        if len(" ".join([*kept, line]).split()) > MOST_WORDS:
            break
        kept.append(line)
    if len(body["lines"]) > len(kept):
        kept.append("The rest is on the screen.")
    return " ".join(kept)


def first(body: dict, tz: tzinfo) -> str:
    parts, event = [], body["schedule"]["firstEvent"]
    if event:
        parts.append(f"First in your calendar: {_words(event['title'])}, at {_clock(datetime.fromisoformat(event['at']), tz)}.")
    if body["priorities"]:
        top = body["priorities"][0]
        parts.append(_stop(f"First to do: {_words(top['title'])}") + " " + _stop(_words(top["reason"], 14)))
    return " ".join(parts) or " ".join(_failed(body)) or "Nothing is waiting for you."
