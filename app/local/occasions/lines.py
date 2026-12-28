"""What is said about an occasion: templates, the person's name and the time in words (VOX-JDG). Pure.

A title is untrusted text. It is only said for an entry that is not certainly an interview, inside quotes, and every
opening has a neutral form without it, which the gate falls back to."""
from __future__ import annotations

from datetime import datetime, timedelta

from app.local.occasions import rules
from app.local.occasions.store import Occasion
from app.local.voice import spoken_time as st

ASK_FROM = timedelta(minutes=10)            # nearer than this only the time is said


def left(x: Occasion, now: datetime) -> timedelta:
    """The true time that is left, to the minute, at least one."""
    return timedelta(minutes=max(1, round((x.starts_at - now).total_seconds() / 60)))


def in_words(d: timedelta) -> str:
    return "one hour" if d == timedelta(hours=1) else st.say_duration(d)


def _to(name: str | None, sentence: str) -> str:
    return f"{name}, {sentence}" if name else sentence[0].upper() + sentence[1:]


def asks(x: Occasion, now: datetime) -> bool:
    """Whether the opening ends in "Are you prepared?"."""
    return x.kind == rules.INTERVIEW and x.sure == rules.CERTAIN and not x.again and left(x, now) >= ASK_FROM


def opening(x: Occasion, *, now: datetime, name: str | None, title: str | None) -> tuple[str, str]:
    """(the line, the same without anything that came from outside)."""
    time = in_words(left(x, now))
    if x.kind == rules.INTERVIEW and x.sure == rules.CERTAIN:
        said = f"your interview is in {time}." if x.again else f"you have an interview in {time}."
        ask = " Are you prepared?" if asks(x, now) else ""
        return _to(name, said) + ask, _to(None, said) + ask
    what = f'"{title}"' if title else "an appointment"
    return _to(name, f"you have {what} in {time}."), _to(None, f"you have an appointment in {time}.")
