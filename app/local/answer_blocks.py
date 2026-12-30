"""What an answer is made of when it is more than text (VOX-ANS): blocks with a type. The engine says what each part is, the app how it looks.

    AnswerBlocks    the blocks in the order in which they are read
    Source          where an entry comes from: a click opens it, and a check can ask whether it was really read in this turn

A block is built by code from what a tool returned (ask/answer/build.py). A model writes `markdown` and nothing else. Times are ISO with an offset, in the
person's own time zone. The text of the same answer stays in `answer`, for whoever does not know blocks.
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

MOST = 50                       # entries of one block


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(_Part):
    domain: str                 # calendar, reminders, todos, promises, mail, health, routine, jobs, books, web
    tool: str                   # the id of GET /v1/tools, or one of VoxScribe's own
    itemId: str | None = None
    url: str | None = Field(None, pattern=r"^https?://")


# ── for any area ─────────────────────────────────────────────────────────────


class Summary(_Part):
    type: Literal["summary"] = "summary"
    text: str = Field(min_length=1, max_length=600)


class Markdown(_Part):
    type: Literal["markdown"] = "markdown"
    text: str


class ListItem(_Part):
    title: str
    due: str | None = None
    overdue: bool = False
    note: str | None = None
    source: Source | None = None


class ListBlock(_Part):
    type: Literal["list"] = "list"
    title: str
    of: str = "things"          # reminders, todos, promises: the app has an icon for each
    items: list[ListItem] = Field(max_length=MOST)
    more: bool = False
    source: Source | None = None


class Steps(_Part):
    type: Literal["steps"] = "steps"
    title: str = ""
    items: list[str] = Field(max_length=MOST)


class Table(_Part):
    type: Literal["table"] = "table"
    columns: list[str]
    rows: list[list[str]] = Field(max_length=MOST)


class Abstain(_Part):
    """What could not be looked at, and what would make it possible. Never a guess in its place."""

    type: Literal["abstain"] = "abstain"
    reason: str
    missing: str | None = None  # the name of the connector
    tool: str | None = None     # its page in Tools, when it has one


# ── calendar ─────────────────────────────────────────────────────────────────


class Event(_Part):
    title: str
    start: str
    end: str
    allDay: bool = False
    calendar: str | None = None
    location: str | None = None
    attendees: list[str] = []
    join: str | None = Field(None, pattern=r"^https?://")
    conflict: bool = False      # it overlaps with another one that is here
    soon: bool = False          # it begins within two hours
    source: Source


class Agenda(_Part):
    type: Literal["agenda"] = "agenda"
    title: str
    timeZone: str
    items: list[Event] = Field(max_length=MOST)
    more: bool = False
    source: Source | None = None


class EventCard(Event):
    type: Literal["event_card"] = "event_card"
    timeZone: str


class Slot(_Part):
    start: str
    end: str


class FreeSlots(_Part):
    type: Literal["free_slots"] = "free_slots"
    title: str
    timeZone: str
    within: str                 # the hours that were looked at, in words
    items: list[Slot] = Field(max_length=MOST)
    source: Source | None = None


# ── places on Google Maps ────────────────────────────────────────────────────


class MapPlace(_Part):
    id: str                     # Google's id of the place: the one thing of Google's that is kept
    title: str
    url: str = Field(pattern=r"^https://")
    km: float | None = None


class MapPlaces(_Part):
    """Shown with its source right under it. The stored form has no names: Google's rules let only the ids be kept (places/maps.py)."""

    type: Literal["map_places"] = "map_places"
    title: str
    items: list[MapPlace] = Field(max_length=MOST)
    about: str | None = None    # what Google writes about them
    source: Literal["Google Maps"] = "Google Maps"      # shown as it stands: never translated, wrapped or changed
    note: str = ""


# ── what a routine found ─────────────────────────────────────────────────────


class RoundupItem(_Part):
    title: str
    url: str = Field(pattern=r"^https?://")     # opened and checked in that run
    site: str = "web"           # ycombinator, ashby, greenhouse, lever: the app has a mark for each
    text: str = ""


class Roundup(_Part):
    """A word before, one line for each find, and what was left out (ask/routines/roundup.py)."""

    type: Literal["roundup"] = "roundup"
    intro: str = ""
    items: list[RoundupItem] = Field(max_length=MOST)
    closing: str = ""


# ── something to be done, after a yes ───────────────────────────────────────


class Row(_Part):
    name: str
    value: str


class ActionFields(_Part):
    """What the person may change before the yes. Times are of the block's own zone, without an offset, as a field for a date and a time has them."""

    title: str
    start: str | None = None    # 2026-05-04T16:00, or 2026-05-04 for a whole day
    end: str | None = None


class ActionCard(_Part):
    """Nothing has been done yet. A yes is sent with `actionId` (POST /v1/ask/actions/{id}); what will be done is kept by the engine."""

    type: Literal["action_card"] = "action_card"
    actionId: str
    actionType: Literal["create_event", "set_reminder", "add_reminder"]
    title: str
    approve: str                # the words on the button
    preview: list[Row]
    fields: ActionFields
    timeZone: str
    risk: Literal["low", "high"] = "low"


class ResultCard(_Part):
    type: Literal["result_card"] = "result_card"
    actionId: str
    state: Literal["done", "failed", "unsure", "cancelled", "expired"]
    title: str
    line: str


Block = Annotated[Summary | Markdown | ListBlock | Steps | Table | Abstain | Agenda | EventCard | FreeSlots | MapPlaces | Roundup | ActionCard | ResultCard, Field(discriminator="type")]


class AnswerBlocks(_Part):
    blocks: list[Block]


class FollowUp(_Part):
    label: str = Field(min_length=1, max_length=60)
    query: str = Field(min_length=1, max_length=300)


_BLOCKS = TypeAdapter(list[Block])


def dumped(blocks: list) -> list[dict]:
    return [b.model_dump(mode="json") for b in blocks]


def read(rows: list[dict]) -> list:
    return _BLOCKS.validate_python(rows)
