"""What an answer looks like on a screen, beside the sentences that say it (VOX-RPL-014).

    with collecting() as cards:     around one turn (turns/client_sessions.py)
        show(Agenda(...))           from whatever answers in it; outside a turn it does nothing

A card repeats what the turn's sentences may say, and nothing else: whoever shows one has asked the gate about every
title in it first. A card is sent to the person who asked, once. It is never stored, logged or given to a model.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

MOST = 50                       # entries on one card


class AgendaItem(BaseModel):
    title: str
    start: datetime | date
    end: datetime | date        # of an all-day entry, the day after the last one
    allDay: bool
    calendar: str | None


class Agenda(BaseModel):
    kind: Literal["agenda"] = "agenda"
    timeZone: str               # the one the sentences speak in
    items: list[AgendaItem]
    more: bool                  # there are more than these


class ChecklistItem(BaseModel):
    title: str
    due: datetime | date | None
    overdue: bool
    list: str | None


class Checklist(BaseModel):
    kind: Literal["checklist"] = "checklist"
    timeZone: str
    items: list[ChecklistItem]
    more: bool


class Preview(BaseModel):
    """Something that will be done after a yes, and has not been. The next turn answers it with `answers`, the id of the
    turn it came with, until `expiresAt`."""

    kind: Literal["preview"] = "preview"
    tool: str
    title: str | None
    when: str | None            # in words, as it is read out
    expiresAt: datetime | None = None


class Note(BaseModel):
    kind: Literal["note"] = "note"
    text: str


Card = Agenda | Checklist | Preview | Note

_shown: ContextVar[list[Card] | None] = ContextVar("voxscribe_cards", default=None)


@contextmanager
def collecting() -> Iterator[list[Card]]:
    cards: list[Card] = []
    token = _shown.set(cards)
    try:
        yield cards
    finally:
        _shown.reset(token)


def shown() -> tuple[Card, ...]:
    """The cards of this turn so far."""
    return tuple(_shown.get() or ())


def show(card: Card) -> None:
    cards = _shown.get()
    if cards is not None:
        cards.append(card)
