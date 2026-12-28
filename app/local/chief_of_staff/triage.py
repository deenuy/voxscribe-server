"""Which mail and events matter, and why (VOX-AGT-017): one level and one reason for each, by rule.

Pure, and it does nothing but answer. What the person said or did decides: a stated person, a stated
priority, a commitment with the sender, a noise entry. What the sender claims ("URGENT", "from the
director") is not looked at, so a mail that gives an order is a mail like any other.

    NOW       needs the person
    TODAY     worth a look today; also where an item lands that no rule decided
    CAN_WAIT  left out of the brief
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.local.chief_of_staff import context as c
from app.local.chief_of_staff.commitments import I_OWE, Commitment

NOW, TODAY, CAN_WAIT = "now", "today", "can_wait"


@dataclass(frozen=True)
class Mail:
    """What a mail connector gives: headers only, and `bulk` from the mail's own list headers or its
    category. `to_me` is false for a copy."""

    id: str
    sender: str                 # the display name, or the address when there is none
    subject: str
    at: datetime
    to_me: bool = True
    bulk: bool = False


@dataclass(frozen=True)
class Event:
    """`start` and `end` are aware instants. An all-day event starts and ends at midnight on this
    device's clock."""

    id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool = False
    calendar: str = ""          # the name of the calendar it stands in


@dataclass(frozen=True)
class Verdict:
    level: str
    why: str
    rank: int | None = None         # of the priority it is about, 0 first
    person: str | None = None       # the stated person it is about


def _about(ctx: c.WorkingContext, person: c.Person | None, text: str) -> Verdict | None:
    rank = c.priority_of(ctx, text)
    if person is not None:
        return Verdict(NOW, f"{person.name} matters to you", rank, person.name)
    return Verdict(NOW, f"About your priority: {ctx.priorities[rank]}", rank) if rank is not None else None


def mail(ctx: c.WorkingContext, item: Mail, commitments: Sequence[Commitment] = ()) -> Verdict:
    person = c.person_named(ctx, item.sender)
    if not item.bulk:
        if person or (item.to_me and not c.noise_of(ctx, f"{item.sender} {item.subject}")):
            if found := _about(ctx, person, item.subject):
                return found
        for x in commitments:
            if x.active and x.person and c.is_person(x.person, item.sender):
                return Verdict(NOW, f"You promised {x.person} something" if x.direction == I_OWE
                               else f"You are waiting for something from {x.person}")
    if noise := c.noise_of(ctx, f"{item.sender} {item.subject}"):
        return Verdict(CAN_WAIT, f"You named this as noise: {noise}")
    if item.bulk:
        return Verdict(CAN_WAIT, "Sent to a list")
    if not item.to_me:
        return Verdict(CAN_WAIT, "You were only copied in")
    return Verdict(TODAY, "Sent to you")


def event(ctx: c.WorkingContext, item: Event) -> Verdict:
    person = c.person_in(ctx, item.title)
    noise = c.noise_of(ctx, item.title)
    if (person or not noise) and (found := _about(ctx, person, item.title)):
        return found
    if noise:
        return Verdict(CAN_WAIT, f"You named this as noise: {noise}")
    return Verdict(TODAY, "In your calendar")
