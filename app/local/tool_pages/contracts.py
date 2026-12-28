"""The types of a tool's page. No tool is named here."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from app.local.cards import Card
from app.local.connectors.services import (
    ALLOWANCE_USED,
    KEY_LOST,
    NO_SECRET,
    REFUSED,
    TOO_MANY_CALLS,
)
from app.local.tools.network import REASON_PRIVACY
from app.local.tools.runtime import ToolOutcome

Kind = Literal["mcp", "built_in", "helper", "http_api"]
Transport = Literal["stdio", "http", "https", "socket"]
# It only reads; it asks before it does anything; it does it at once and says so.
Effect = Literal["read", "ask", "does"]
Icon = Literal["person", "books", "page", "list", "calendar", "clock", "sum", "weather", "web"]
PartState = Literal[
    "working", "not_answering", "not_available", "unknown",             # a server, or the tool itself
    "running", "not_installed", "not_running", "untrusted", "outdated",  # a helper app
    "granted", "not_asked", "denied", "restricted", "write_only",       # a permission of macOS
    "allowed", "off", "yes", "saved", "needed", "refused",              # the internet, a key
    "approved", "changed"]                                              # what the server says of its tools


@dataclass(frozen=True)
class Connection:
    type: Kind = "built_in"
    transport: Transport | None = None      # None inside the engine
    server: str | None = None               # what answers
    address: str | None = None              # host and port, never a path, a name or a key
    provider: str | None = None             # who the data comes from
    startedBy: Literal["engine", "somebody_else", "nobody"] | None = None   # nobody: it runs on the internet


@dataclass(frozen=True)
class Setting:
    label: str
    value: str | None                       # None: not set
    name: str | None = None                 # the engine's setting; None for one that is changed in the app
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Example:
    text: str
    effect: Effect = "read"
    uses: str | None = None                 # the record it needs, when the tool can work in part
    icon: Icon | None = None                # what kind of question it is, for a small mark beside it


@dataclass(frozen=True)
class Part:
    """Something that has to work, by itself."""

    label: str
    state: PartState


@dataclass(frozen=True)
class Step:
    """The next thing the person has to do."""

    badge: str                              # in two words
    title: str
    text: str
    command: str | None = None              # to copy, for one who would rather do it by hand
    note: str | None = None
    action: str | None = None               # what a button says that has the engine do its part (Profile.act)
    done: str | None = None                 # what to say once it did
    review: bool = False                    # there is a change to look at and approve (GET /v1/tools/{id}/changes)


@dataclass(frozen=True)
class Health:
    """What can be told without using the tool."""

    parts: list[Part]
    next: Step | None = None
    blocked: Mapping[str, str] = field(default_factory=dict)    # a record that cannot be used, and the code why


@dataclass(frozen=True)
class Verified:
    """One real, harmless use."""

    label: str
    ok: bool
    reasonCode: str | None
    sample: str | None                      # never something of the person's: a count, or the answer to a public question
    durationMs: int


@dataclass(frozen=True)
class Now:
    """What is there at this moment, read from the person's own data."""

    label: str
    card: Card | None                       # None: `reasonCode` says why it could not be read
    empty: str                              # what to say when there is nothing
    reasonCode: str | None = None


_ANSWERED = (REFUSED, TOO_MANY_CALLS, ALLOWANCE_USED, "tool_changed", "tool_missing", "bad_answer")

Row = Mapping[str, Any]                     # an entry of tools/listing.py


def health_of(row: Row) -> Health:
    """For a tool with no parts of its own to look at: from its state in the list."""
    why, works = row["reasonCode"], row["state"] == "ready"
    # Refused, busy or changed is an answer too: only silence is "not answering".
    answers = works or why in _ANSWERED
    if row["network"] == "none":
        return Health([Part("Built in", "working" if works else "not_available"), Part("Works offline", "yes")])
    offline = why == REASON_PRIVACY
    parts = [Part("Internet", "off" if offline else "allowed")] if row["network"] == "remote" else []
    waits = offline or why in (NO_SECRET, KEY_LOST, REFUSED)
    parts.append(Part("Server", "working" if answers else "unknown" if waits else "not_answering"))
    if row["needsSecret"]:
        parts.append(Part("Key", "needed" if why in (NO_SECRET, KEY_LOST) else "refused" if why == REFUSED else "saved"))
    return Health(parts)


async def used(label: str, call: Awaitable[ToolOutcome], sample: Callable[[ToolOutcome], str | None]) -> Verified:
    """One call through the tool runtime, which is what bounds, permits and records it."""
    began = time.monotonic()
    out = await call
    return Verified(label, out.executed, out.error_code, sample(out) if out.executed else out.line, int((time.monotonic() - began) * 1000))


async def _plain(_app, row: Row) -> Health:
    return health_of(row)


async def _no_settings(_app) -> list[Setting]:
    return []


@dataclass(frozen=True)
class Profile:
    """One tool. Only the first four have to be given."""

    id: str
    can: Mapping[str, str]                  # record -> what it does, in three words
    limits: str                             # what it never does
    examples: tuple[Example, ...] = ()
    connection: Callable[[Any], Connection] = lambda _app: Connection()
    settings: Callable[[Any], Awaitable[list[Setting]]] = _no_settings
    steps: Callable[[], Mapping[str, tuple[str, ...]]] = dict
    health: Callable[[Any, Row], Awaitable[Health]] = _plain
    verify: Callable[[Any], Awaitable[list[Verified]]] | None = None     # None: its state is all there is to check
    act: Callable[[Any], Awaitable[bool]] | None = None  # do the engine's part of the next step: open a window, never install or allow
    now: Callable[[Any], Awaitable[list[Now]]] | None = None     # the person's own entries. None: it has none
    placeholder: str | None = None          # what the empty field on its page says
    asks: str | None = None                 # what `verify` asks, as the page says before it is pressed
