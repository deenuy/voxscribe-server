"""The words of a banner on the person's Mac (VOX-NTF-004). Pure: fixed templates, the time, and the words the gate let
into the outbox.

    words(...)          what it says while somebody is at the Mac
    neutral(...)        the same for a locked screen: the kind and the time, and nothing the person wrote

A time and not "in one hour" stands in the title, because a banner stays in the list of the system after that hour.
"""
from __future__ import annotations

from datetime import datetime, tzinfo

from app.local.outbox import store as o

NEWS = "There is news about something you asked me to look out for."
# What a phone or a locked screen says of a nudge: its kind, which stands in the key of its row ("nudge:<kind>:..."), and nothing more.
NUDGES = {"meeting_soon": "A meeting starts soon.", "time_to_leave": "It is almost time to leave.", "conflict": "Two things in your calendar overlap.",
          "commitment_due": "Something you promised is due."}
ASK_FROM_MINUTES = 10           # nearer than this nobody is asked whether they are prepared


def _nudge(notice: o.Notice) -> str:
    return NUDGES.get(notice.key.split(":")[1], "Vox has something for you.")


def _in(minutes: int) -> str:
    known = {60: "one hour", 120: "two hours", 1: "one minute"}
    return f"In {known.get(minutes, f'{minutes} minutes')}."


def words(notice: o.Notice, now: datetime, tz: tzinfo) -> tuple[str, str]:
    """(title, body)."""
    at = notice.about_at.astimezone(tz).strftime("%H:%M")
    minutes = round((notice.about_at - now).total_seconds() / 60)
    if notice.kind == o.REMINDER:
        return "Reminder", notice.text or f"You set it for {at}."
    if notice.kind == o.TIMER:
        return "Timer", f"It ended at {at}." if minutes < -1 else "It is done."
    if notice.kind == o.BRIEF:
        return "Your brief is ready", "Open it when you like."
    if notice.kind == o.ROUTINE:
        first, _, rest = notice.text.partition(". ")
        return first, rest or "Open it when you like."
    if notice.kind == o.WATCH:
        first, _, rest = (notice.text or NEWS).partition(". ")
        return first.strip(".") + ".", rest or "Open it to see what was found."
    if notice.kind == o.NUDGE:
        return "Vox", notice.text or _nudge(notice)
    title = f"{'Interview' if notice.kind == o.INTERVIEW else notice.text or 'Appointment'} at {at}"
    if minutes < 1:
        return title, "It begins now."
    return title, _in(minutes) + (" Are you prepared?" if notice.kind == o.INTERVIEW and minutes >= ASK_FROM_MINUTES else "")


def neutral(notice: o.Notice, tz: tzinfo) -> tuple[str, str]:
    if notice.kind == o.NUDGE:
        return "VoxScribe", _nudge(notice)
    at = notice.about_at.astimezone(tz).strftime("%H:%M")
    return "VoxScribe", {o.REMINDER: f"A reminder for {at}.", o.TIMER: "A timer has ended.",
                         o.BRIEF: "Your brief is ready.", o.WATCH: NEWS, o.ROUTINE: "Something you asked for is ready."}.get(notice.kind, f"An appointment at {at}.")
