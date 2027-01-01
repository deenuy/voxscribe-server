"""What is said about a watch: templates filled from rows (VOX-WCH-001, 005, 006, 008). Pure.

A title is never part of a spoken line. The name of a paper is, and it comes from outside: each line has a neutral form
without it that the gate falls back to. No line gives advice, and none is worded like a claim that the gate stops (gate.py).
"""
from __future__ import annotations

from datetime import datetime, timedelta, tzinfo

from app.local.counting import form
from app.local.responsibilities import events as ev
from app.local.responsibilities import store as s
from app.local.voice import spoken_time as st

FIRST, SEVERAL, CONFIRMED, NOT_CHECKED, ALREADY = "first", "several", "confirmed", "unchecked", "already"
SILENT, WORKING, MONTH, OVER, TAKEN_BACK = "silent", "working", "month", "over", "taken_back"
STAGES = (FIRST, SEVERAL, CONFIRMED, NOT_CHECKED, ALREADY, SILENT, WORKING, MONTH, OVER, TAKEN_BACK)
WITH_FINDING = (FIRST, SEVERAL, CONFIRMED, NOT_CHECKED, ALREADY, TAKEN_BACK)

TITLES = {FIRST: "A first sign", SEVERAL: "Several sources report it", CONFIRMED: "It is confirmed", NOT_CHECKED: "Something new, not checked",
          ALREADY: "This may have happened already", SILENT: "I could not look for a day", WORKING: "I can look again",
          MONTH: "30 days without a sign", OVER: "The watch has ended", TAKEN_BACK: "It was taken back"}
NEUTRAL = {SILENT: "One of your watches could not look for a day.", MONTH: "One of your watches has had no sign for 30 days.",
           OVER: "One of your watches has ended.", CONFIRMED: "Something you asked me to look out for is confirmed. That watch has ended."}
NEUTRAL_LINE = "There is news about something you asked me to look out for."
_SAYS = {s.HAPPENED: "reports it", s.ANNOUNCED: "reports that it is coming", s.RUMOUR: "says that it may happen"}


def topic(w: s.Watch) -> str:
    return ev.topic(w.subject, w.role, w.event, w.event_words)


def happened(w: s.Watch) -> str:
    return f"{ev.who(w.subject, w.role)} is leaving" if w.event == "leaves" else topic(w)


def capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def on(at: datetime | None, now: datetime, tz: tzinfo) -> str:
    return f", published {st.say_moment(at, now=now, tz=tz)}" if at is not None else ""


def how_often(seconds: int) -> str:
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        if seconds % size == 0:
            n = seconds // size
            return f"every {unit}" if n == 1 else f"every {st.number_words(n)} {unit}s"
    return f"every {seconds} seconds"


def line(stage: str, w: s.Watch, f: s.Finding | None, *, now: datetime, tz: tzinfo, others: list[s.Finding] = ()) -> str:
    what = topic(w)
    who = f.publisher if f else ""
    when = on(f.published_at, now, tz) if f else ""
    if stage == FIRST:
        return f"A first sign about {what}. One source, {who}, {_SAYS.get(f.kind, 'reports it')}{when}. It is not confirmed."
    if stage == SEVERAL:
        names = [o.publisher for o in others] or [who]
        said = f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]
        return f"{capital(st.number_words(max(2, len(names))))} sources now report on {what}: {said}. No source of record has confirmed it."
    if stage == CONFIRMED:
        return f"It is confirmed: {happened(w)}. That comes from {who}{when}. That was what I was watching for, so I have stopped."
    if stage == NOT_CHECKED:
        more = f", and {st.number_words(len(others) - 1)} more like it" if len(others) > 1 else ""
        return f"Something new about {what}, from {who}{when}{more}. It is not checked: I could not judge what it says."
    if stage == ALREADY:
        return f"This may have happened already: {happened(w)}. {capital(who)} {_SAYS.get(f.kind, 'reports it')}{when}. Say stop if that was it. Otherwise I go on."
    if stage == TAKEN_BACK:
        return f"It was taken back. {capital(who)} now says otherwise about {what}{when}."
    return {SILENT: f"None of my sources has answered for a day, so I could not look for news of {what}. I go on trying.",
            WORKING: f"My sources answer again, and the watch for {what} goes on.",
            MONTH: f"For 30 days there was no sign of {what}. Shall I go on? Without an answer I do.",
            OVER: f"The day you named has come. The watch for {what} has ended."}[stage]


def neutral(stage: str) -> str:
    return NEUTRAL.get(stage, NEUTRAL_LINE)


# ── handing it over ──────────────────────────────────────────────────────────

CHANNEL = "I can tell you here on the Mac, but I can't reach your phone yet"
LATE = "News can move a price within seconds, and a look {often} can come after that"
SHALL_I = "Shall I?"
LOOKING = "I'm taking the first look now."
STARTED = "I have started."
NO_RECORD = "I don't know the company's own news page, so I may not be able to confirm it. You can add it on the Agents screen."
MAY_I_WAKE = "May I make a sound for this one in your quiet hours?"
MAY = "Okay, for this one I may."
MAY_NOT = "Okay, in quiet hours it waits."
NO_SOURCE = "It is kept, but no source answered my first look, so I have not started. I try again shortly, and you can ask me how it goes."
NO_CHANNEL = "It is kept and I looked once, but nothing that could tell you is connected. Open VoxScribe on your Mac."
NOT_SAVED = "I could not save that, so nothing has started."
THERE = "That one is there already."
LEFT = "Okay, I left it."
NO_SUBJECT = "I need a company or a person and what should happen, so nothing has started."
TOO_MANY = "You have fifty watches already, so I did not add one. Stop one first."
ADVICE = "I can give you what is published, by whom and when, but no advice on buying or selling. That is yours to decide."


def until_when(until: datetime, now: datetime, tz: tzinfo) -> str:
    """ "until the end of Friday the first", or "until Monday the fourth at nine in the morning"."""
    local = until.astimezone(tz)
    if (local.hour, local.minute) == (0, 0):
        noon = (local - timedelta(hours=12)).astimezone(tz)
        return f"until the end of {st.say_moment(noon, now=now, tz=tz).rsplit(' at ', 1)[0].removeprefix('on ')}"
    return f"until {st.say_moment(until, now=now, tz=tz).removeprefix('on ')}"


def read_back(w_topic: str, sources: str, every_s: int, until: datetime | None, shares: bool, *, now: datetime, tz: tzinfo) -> list[str]:
    """At most three sentences: what, where, how often and until when; how the person hears of it, and what cannot be done; the question."""
    ends = f"{until_when(until, now, tz)} or until it is confirmed" if until else "until it is confirmed or you tell me to stop"
    often = how_often(every_s)
    first = f"{capital(often)} I would look for news of {w_topic}, in {sources}, and tell you at the first sign, {ends}."
    late = f"; and n{LATE[1:].format(often=often)}" if shares else ""
    return [first, f"{CHANNEL}{late}.", SHALL_I]


def ago(d: timedelta) -> str:
    minutes = round(d.total_seconds() / 60)
    if minutes < 1:
        return "less than a minute ago"
    if minutes < 90:
        return f"{st.number_words(minutes) if minutes <= 20 else minutes} {form(minutes, 'minute')} ago"
    hours = round(minutes / 60)
    return f"{hours} hours ago" if hours < 48 else f"{round(hours / 24)} days ago"
