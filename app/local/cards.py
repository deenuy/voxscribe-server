"""What an answer looks like on a screen, beside the sentences that say it (VOX-RPL-014).

    with collecting() as cards:     around one turn (turns/client_sessions.py)
        show(Agenda(...), app)      from whatever answers in it; outside a turn it does nothing

A card is made from what a tool returned, by rule: never from the sentences, and never by a model. It repeats what they may
say and nothing else, so the gate is asked about every word in it that came from outside, before it is shown:

    checked(card, may_say)      the card with a neutral name for each title that may not be said, and without such a text

A card is sent to the person who asked. It is never logged or given to a model. A turn's card is not stored. A run's is in the
run's working state (agents/state.py), beside what the run read, and goes with it.

A sentence that says that the work has begun is `Progress`: it is no part of the answer.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal, get_args
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, TypeAdapter

MOST = 50                       # entries on one card
TITLE_CHARS, TEXT_CHARS = 300, 4_000
UNSAYABLE = "something I can't read out"


class Progress(str):
    """A line that says that the work is under way, such as "I'm looking that up". It is said like any other, and whoever
    shows the answer leaves it out."""


def _within(limit: int) -> Any:
    return AfterValidator(lambda text: text if len(text) <= limit else f"{text[:limit - 3].rstrip()}...")


@dataclass(frozen=True)
class _Outside:
    """These words came from outside. A title is a name inside a sentence; a text is sentences of its own."""

    title: bool


Title = Annotated[str, _within(TITLE_CHARS), _Outside(title=True)]
Text = Annotated[str, _within(TEXT_CHARS), _Outside(title=False)]


class AgendaItem(BaseModel):
    title: Title
    start: datetime | date
    end: datetime | date        # of an all-day entry, the day after the last one
    allDay: bool
    calendar: Title | None


class Agenda(BaseModel):
    kind: Literal["agenda"] = "agenda"
    timeZone: str               # the one the sentences speak in
    items: list[AgendaItem]
    more: bool                  # there are more than these


class ChecklistItem(BaseModel):
    title: Title
    due: datetime | date | None
    overdue: bool
    list: Title | None


class Checklist(BaseModel):
    kind: Literal["checklist"] = "checklist"
    timeZone: str
    items: list[ChecklistItem]
    more: bool
    toDo: bool = True           # False: a list of things that are not to be ticked off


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


class Book(BaseModel):
    title: Title
    authors: Annotated[list[Title], Field(max_length=10)]
    year: int | None
    pages: int | None


class Books(BaseModel):
    kind: Literal["books"] = "books"
    asked: Literal["authors", "year", "pages"] | None = None    # the one fact that was asked for, of the one book
    closest: bool = False       # none is clearly what was asked for; these come nearest
    items: Annotated[list[Book], Field(max_length=30)]
    more: bool = False
    note: Text | None = None    # what else has to be known: another edition, that there are more


class Passage(BaseModel):
    title: Title                # of the book
    section: Title | None = None
    page: int | None = None     # None: the library's summary of it
    text: Text


class Passages(BaseModel):
    """What a book says, with where it stands. `answer` was written from it; without one, the text is the answer."""

    kind: Literal["passages"] = "passages"
    answer: Text | None = None
    items: Annotated[list[Passage], Field(max_length=5)]
    more: bool = False
    note: Text | None = None


class OutlineItem(BaseModel):
    title: Title
    page: int | None


class Outline(BaseModel):
    """The chapters of one book."""

    kind: Literal["outline"] = "outline"
    title: Title
    items: Annotated[list[OutlineItem], Field(max_length=60)]
    more: bool = False
    note: Text | None = None


class WeatherDay(BaseModel):
    day: date
    sky: str
    high: int
    low: int
    wet: int | None             # the chance of rain or snow, in percent


class Weather(BaseModel):
    kind: Literal["weather"] = "weather"
    place: Title
    now: int | None             # degrees Celsius, like every other here
    sky: str | None
    days: Annotated[list[WeatherDay], Field(max_length=7)]
    source: str                 # has to be shown beside a forecast
    note: str | None = None     # the answer to "will it rain"


class Link(BaseModel):
    title: Title
    site: str                   # its host, for a person to know it by
    url: Annotated[str, Field(pattern=r"^https://", max_length=2_000)]
    text: Text | None = None


class Links(BaseModel):
    """Pages on the web. `answer` was written from them."""

    kind: Literal["links"] = "links"
    answer: Text | None = None
    items: Annotated[list[Link], Field(max_length=5)]
    more: bool = False
    note: Text | None = None    # why there is no answer, when there is none


class Value(BaseModel):
    """One figure: a sum, or how long is left."""

    kind: Literal["value"] = "value"
    label: str                  # what it is of
    value: str


class Trouble(BaseModel):
    """The tool did not answer: the sentences say why, and `reasonCode` is why as a code. It stands alone: when something
    did come back, that is shown."""

    kind: Literal["trouble"] = "trouble"
    reasonCode: str | None


Card = Agenda | Checklist | Preview | Note | Books | Passages | Outline | Weather | Links | Value | Trouble
AnyCard = Annotated[Card, Field(discriminator="kind")]
_ANY: TypeAdapter[Card] = TypeAdapter(AnyCard)


def read(record: dict[str, Any]) -> Card:
    """A card that was kept as plain JSON. Raises ValueError for what is none."""
    return _ANY.validate_python(record)


def link(title: str, url: str, text: str = "") -> Link | None:
    """A page on the web, or None for an address that is not one to open: only https, with a host and no user in it."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return None
    # A host with other letters than these can look like one that it is not.
    named = re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", host) is not None
    if parts.scheme != "https" or not named or "@" in parts.netloc or port not in (None, 443) or re.search(r"[\s\\\x00-\x1f]", url) or len(url) > 2_000:
        return None
    site = host.removeprefix("www.")
    return Link(title=title.strip() or site, site=site, url=url, text=text.strip() or None)


# ── the gate ─────────────────────────────────────────────────────────────────

_SENTENCE = re.compile(r"(?<=[.!?])\s+")
MaySay = Callable[[str], bool]


def gate_of(app) -> MaySay:
    """Whether the session's gate lets a sentence pass. A gate that fails says no."""
    # Here, because the gate belongs to the voice and the tools import this module.
    from voxscribe.session.ports import GATE_PASS

    from app.local.voice.adapters.gate_policy import CorePolicyGate, session_policy

    gate = CorePolicyGate(session_policy(app))

    def may_say(sentence: str) -> bool:
        try:
            return gate.check(sentence, (), user_text="").decision == GATE_PASS
        except Exception:  # noqa: BLE001 - fail closed
            return False
    return may_say


def checked(card: Card, may_say: MaySay) -> Card:
    """The card with nothing in it that may not be said. A title is judged as in a calendar: inside a sentence of its own."""
    return _checked(card, may_say)


def _checked(model: BaseModel, may_say: MaySay) -> Any:
    changed: dict[str, Any] = {}
    for name, field in type(model).model_fields.items():
        value, outside = getattr(model, name), _outside(field.annotation, field.metadata)
        if isinstance(value, list):
            changed[name] = [_checked(v, may_say) if isinstance(v, BaseModel) else _said(v, outside, may_say) for v in value]
        else:
            changed[name] = _said(value, outside, may_say)
    return model.model_copy(update=changed)


def _outside(annotation: Any, marks: Iterable[Any] = ()) -> _Outside | None:
    """How a field's words came to be, also inside `Title | None` and `list[Title]`."""
    own = next((m for m in marks if isinstance(m, _Outside)), None)
    parts = (annotation, *get_args(annotation)) if own is None else ()
    return own or next((m for part in parts for m in getattr(part, "__metadata__", ()) if isinstance(m, _Outside)), None)


def _said(value: Any, outside: _Outside | None, may_say: MaySay) -> Any:
    if not isinstance(value, str) or outside is None or not value:
        return value
    if outside.title:
        return value if may_say(f"At noon, {value}.") else UNSAYABLE
    return value if all(may_say(s) for s in _SENTENCE.split(value) if s.strip()) else ""


# ── a turn's cards ───────────────────────────────────────────────────────────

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


def show(card: Card, app: Any = None) -> None:
    """`app` where the card has words from outside that nobody has asked the gate about yet: it is asked here, so that whoever
    passes the card on, now or later, passes on nothing that was not."""
    cards = _shown.get()
    if cards is None:
        return
    if app is not None:
        card = checked(card, gate_of(app))
    if isinstance(card, Trouble) and cards:         # an answer, or the first thing that went wrong, is there already
        return
    cards[:] = [c for c in cards if not isinstance(c, Trouble)]
    cards.append(card)
