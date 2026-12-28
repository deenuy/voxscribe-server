"""What the chief of staff's tests share. Invented people and words only."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.local.chief_of_staff import brief, sources, triage
from app.local.chief_of_staff.commitments import I_OWE, OPEN, WAITING, Commitment
from app.local.chief_of_staff.context import Person, WorkingContext

TZ = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 28, 7, 0, tzinfo=TZ)          # a Monday
TODAY = NOW.date()
CONTEXT = WorkingContext(priorities=("Finish the kitchen", "The Harbour proposal"),
                         people=(Person("Sam Rivera", "my manager"), Person("Lena", "my daughter")),
                         noise=("football", "sale"))


def at(hour: int, minute: int = 0, day: int = 0) -> datetime:
    return NOW.replace(hour=hour, minute=minute) + timedelta(days=day)


def event(title: str, hour: int = 9, **kw) -> triage.Event:
    return triage.Event(kw.pop("id", title), title, at(hour), at(hour + 1), **kw)


def mail(sender: str, subject: str, **kw) -> triage.Mail:
    return triage.Mail(kw.pop("id", subject), sender, subject, kw.pop("at", at(6)), **kw)


def promise(what: str, person: str | None = None, *, direction: str = I_OWE, due: date | None = None,
            made: datetime = NOW, **kw) -> Commitment:
    return Commitment(id=what, direction=direction, what=what, person=person, due_on=due,
                      state=OPEN if direction == I_OWE else WAITING, source_kind="turn", source_ref=None,
                      created_at=made, closed_at=None, closed_by=None, **kw)


def ok(*items) -> sources.Reading:
    return sources.Reading(sources.OK, items)


def readings(calendar=None, mail=None, weather=None) -> sources.Readings:
    return sources.Readings(calendar or ok(), mail or ok(), weather or ok())


def facts(**kw) -> brief.Facts:
    return brief.Facts(**{"now": NOW, "tz": TZ, "context": CONTEXT, "readings": readings(), **kw})


def everything(_text: str) -> bool:
    return True
