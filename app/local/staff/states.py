"""What a piece of work is, the states it goes through, and which change is allowed. Pure: no database, no clock.

A piece of work (an assignment) is owned by one member of the staff. It is ACTIVE from the moment it is accepted until it closes, also
while it sleeps: waiting is a row with something that wakes it, and uses no computing.

    open     queued     accepted, not started
             working    doing something now
             sleeping   waits for a time (wake_at)
             watching   waits for an event or a condition (wake_on)
             needs_you  waits for the person: an answer, an approval, a sign-in
             retrying   recovers from an error
             paused     stopped by the person, still open
    closed   completed, expired, cancelled, failed

Everything that changes a state asks `check` first. A run that failed is told on that run: work that comes back goes on.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

ALWAYS_ON, STANDING, SCHEDULED, WATCH, MISSION, ONE_OFF, SYSTEM = "always_on", "standing", "scheduled", "watch", "mission", "one_off", "system"
TYPES = (ALWAYS_ON, STANDING, SCHEDULED, WATCH, MISSION, ONE_OFF, SYSTEM)

QUEUED, WORKING, SLEEPING, WATCHING, NEEDS_YOU, RETRYING, PAUSED = "queued", "working", "sleeping", "watching", "needs_you", "retrying", "paused"
OPEN = (QUEUED, WORKING, SLEEPING, WATCHING, NEEDS_YOU, RETRYING, PAUSED)
COMPLETED, EXPIRED, CANCELLED, FAILED = "completed", "expired", "cancelled", "failed"
CLOSED = (COMPLETED, EXPIRED, CANCELLED, FAILED)
STATES = OPEN + CLOSED

PAUSE, RESUME, CANCEL, EXTEND, RUN_NOW = "pause", "resume", "cancel", "extend", "run_now"
ACTIONS = (PAUSE, RESUME, CANCEL, EXTEND, RUN_NOW)

MUST_END = (WATCH, MISSION)                     # these have an end from the first day
WATCH_FOR, MISSION_FOR = timedelta(days=30), timedelta(days=14)
VOX = "vox"                                     # the owner of what belongs to no agent of the person

# How each kind may close. Work that comes back is not closed by a time of it that failed, and the chief's own post never closes.
_ENDS: dict[str, frozenset[str]] = {
    ALWAYS_ON: frozenset(),
    STANDING: frozenset({CANCELLED, EXPIRED}), SCHEDULED: frozenset({CANCELLED, EXPIRED}), SYSTEM: frozenset({CANCELLED}),
    WATCH: frozenset({COMPLETED, EXPIRED, CANCELLED}),
    MISSION: frozenset(CLOSED), ONE_OFF: frozenset(CLOSED),
}
# Between open states: only what was being done can be tried again, and what was paused first goes back to where it waits.
_NOT_INTO: dict[str, frozenset[str]] = {
    QUEUED: frozenset({RETRYING}), SLEEPING: frozenset({RETRYING}), WATCHING: frozenset({RETRYING}), NEEDS_YOU: frozenset({RETRYING}),
    PAUSED: frozenset({RETRYING, WORKING}), WORKING: frozenset(), RETRYING: frozenset(),
}


class NotAllowed(Exception):
    """A change that the rules refuse. `code` says which one; there is no text of the person's in it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check(kind: str, before: str, to: str) -> bool:
    """Whether work of this kind changes. False: it is so already, and there is nothing to write. NotAllowed: closed, never_closes,
    ends_otherwise, not_paused (always on), or not_from_here."""
    if kind not in TYPES or before not in STATES or to not in STATES:
        raise ValueError("no such kind of work or state")
    if before == to:
        return False
    if before in CLOSED:
        raise NotAllowed("closed")
    if to in CLOSED:
        if to not in _ENDS[kind]:
            raise NotAllowed("never_closes" if kind == ALWAYS_ON else "ends_otherwise")
        return True
    if kind == ALWAYS_ON and to == PAUSED:
        raise NotAllowed("always_on")
    if to in _NOT_INTO[before]:
        raise NotAllowed("not_from_here")
    return True


@dataclass(frozen=True)
class Approval:
    """What waits for the person's yes, as /v1/approvals has it. The yes itself is given there."""

    id: str
    read_back: str
    args_digest: str
    expires_at: datetime
    side_effect: str = ""                       # with `confirm`: whether a second step is asked for before the yes
    confirm: str = ""
    tainted: bool = False                       # something from outside was read before it was asked


@dataclass(frozen=True)
class Assignment:
    """One piece of work as the board shows it. `id` is "<source_kind>:<source_id>", here, in the API and in the rows of store.py."""

    source_kind: str
    source_id: str
    type: str
    title: str                                  # the person's own words or a name: never in a log
    state: str
    owner_id: str = VOX                         # an agent of the person, or VOX
    goal: str = ""
    state_reason: str = ""                      # a code: overdue, late, no_source, network_off, ...
    doing: str = ""                             # what it does now, in words, only while it works
    step: int | None = None                     # the step it is at, from 1; None: it has none that are counted
    steps: int | None = None                    # of how many. Both only when the work itself counts them
    wake_at: datetime | None = None
    wake_on: str = ""                           # a code of what wakes it: news, calendar, answer, approval
    expires_at: datetime | None = None
    done_when: str = ""
    created_by: str = "person"                  # person or engine
    created_at: datetime | None = None
    updated_at: datetime | None = None
    closed_at: datetime | None = None
    parent_id: str | None = None
    last_outcome: str = ""                      # of its last run: ok, nothing_new, failed, missed. Empty: none yet
    last_at: datetime | None = None
    actions: tuple[str, ...] = ()               # what its source can do with it as it stands now
    approvals: tuple[Approval, ...] = ()
    opens: tuple[str, str] | None = None        # where it is at home in the app: (routine | thread | watch | run | brief, its id)
    trouble: bool = False                       # something is wrong that a person should see

    def __post_init__(self) -> None:
        if self.type not in TYPES or self.state not in STATES or not set(self.actions) <= set(ACTIONS):
            raise ValueError("no such kind of work, state or action")
        if self.type in MUST_END and self.open and self.expires_at is None:
            raise ValueError("a watch and a mission have an end")

    @property
    def id(self) -> str:
        return f"{self.source_kind}:{self.source_id}"

    @property
    def open(self) -> bool:
        return self.state in OPEN

    def but(self, **changes) -> Assignment:
        return replace(self, **changes)


@dataclass(frozen=True)
class Run:
    """One time that it was worked on."""

    id: str
    state: str                                  # working, retrying, completed, failed, cancelled
    started_at: datetime | None
    ended_at: datetime | None = None
    attempt: int = 1
    outcome: str = ""                           # a code, as last_outcome
    error: str = ""                             # a code
    note: str = ""                              # what came of it in a few words, such as "3 new"


@dataclass(frozen=True)
class Event:
    at: datetime
    to_state: str
    from_state: str = ""
    note: str = ""                              # a code or a few words


@dataclass(frozen=True)
class History:
    runs: tuple[Run, ...] = ()                  # the newest first
    events: tuple[Event, ...] = field(default=())       # changes of state that its source wrote down, the newest first
