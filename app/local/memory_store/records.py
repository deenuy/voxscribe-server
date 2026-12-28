"""What a remembered item, a grant and a memory event are, and the rules on trust (ADR 0006).

Pure: no database and no clock. app/local/memory_store/store.py applies these rules to rows.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

PERSON, TENANT, AGENT, SHARED, SESSION = "person", "tenant", "agent", "shared", "session"
SCOPES = (PERSON, TENANT, AGENT, SHARED, SESSION)

EPISODIC, SEMANTIC, PROCEDURAL, PINNED_PROFILE = "episodic", "semantic", "procedural", "pinned_profile"
TYPES = (EPISODIC, SEMANTIC, PROCEDURAL, PINNED_PROFILE)

OWNER_ASSERTED = "owner_asserted"
USER_STATED = "user_stated"
AGENT_INFERRED = "agent_inferred"
EXTERNAL_UNTRUSTED = "external_untrusted"
TRUSTS = (OWNER_ASSERTED, USER_STATED, AGENT_INFERRED, EXTERNAL_UNTRUSTED)
_RANK = {OWNER_ASSERTED: 3, USER_STATED: 2, AGENT_INFERRED: 1, EXTERNAL_UNTRUSTED: 0}

ACTIVE, QUARANTINED, CONFLICT, SUPERSEDED = "active", "quarantined", "conflict", "superseded"
STATES = (ACTIVE, QUARANTINED, CONFLICT, SUPERSEDED)

OWNER = "owner"             # an actor and a source kind: the person, through the control plane
ENGINE = "engine"           # an actor: engine code that writes for no role
SOURCE_TURN = "turn"        # what the person said or typed to the assistant
SOURCE_AGENT = "agent"      # what a role concluded itself
SOURCE_BOOK = "book"

# Every kind that is not here (a tool, a mail, a calendar, a web page, a kind nobody thought of) came
# from outside and is untrusted.
_TRUST_BY_SOURCE = {OWNER: OWNER_ASSERTED, SOURCE_TURN: USER_STATED, SOURCE_AGENT: AGENT_INFERRED}

MAX_CONTENT_CHARS = 4000


class MemoryRefused(Exception):
    """A write or a control the rules refuse. `code` names the rule; no remembered word is in it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def trust_for(source_kind: str) -> str:
    return _TRUST_BY_SOURCE.get(source_kind, EXTERNAL_UNTRUSTED)


def content_hash(content: str) -> str:
    """The same words give the same hash, whatever their case and spacing."""
    return hashlib.sha256(" ".join(content.split()).casefold().encode()).hexdigest()


@dataclass(frozen=True)
class NewItem:
    """Something to remember, as engine code states it. There is no trust field: the store sets the
    trust from `source_kind`, which engine code fills and a model never does."""

    scope: str
    type: str
    content: str
    source_kind: str
    source_ref: str | None = None
    written_by: str | None = None       # the role; None for the owner or the engine
    person: str | None = None
    agent: str | None = None            # whose item it is, for the scopes agent and shared
    session_id: str | None = None
    subject: str | None = None          # what a fact is about, and which fact: "home", "city"
    predicate: str | None = None

    def __post_init__(self) -> None:
        if self.scope not in SCOPES or self.type not in TYPES:
            raise ValueError("memory: unknown scope or type")
        if not self.content.strip() or len(self.content) > MAX_CONTENT_CHARS:
            raise MemoryRefused("content_length")
        if self.source_kind == SOURCE_BOOK:
            raise MemoryRefused("book_text")            # read live from the library, never kept
        if self.source_kind == OWNER and self.written_by is not None:
            raise MemoryRefused("source_mismatch")      # no role speaks as the owner
        if self.scope in (AGENT, SHARED):
            if self.agent is None or self.written_by not in (None, self.agent):
                raise MemoryRefused("scope_mismatch")   # a role writes into its own items only
        elif self.agent is not None:
            raise MemoryRefused("scope_mismatch")
        if (self.scope == SESSION) != (self.session_id is not None):
            raise MemoryRefused("scope_mismatch")
        if self.person is not None and self.scope != PERSON:
            raise MemoryRefused("scope_mismatch")
        if (self.type == SEMANTIC) != (bool(self.subject) and bool(self.predicate)):
            raise MemoryRefused("fact_incomplete")
        for name in ("subject", "predicate"):
            if value := getattr(self, name):
                object.__setattr__(self, name, " ".join(value.split()).casefold())

    @property
    def trust(self) -> str:
        return trust_for(self.source_kind)


def first_state(item: NewItem, *, flagged: bool) -> str:
    """Whether an item may be used at once or waits for the owner. It waits when the scan flagged it,
    when it is a routine the owner did not write, and when it came from outside and is anything but
    an episode."""
    if flagged:
        return QUARANTINED
    if item.type == PROCEDURAL and item.trust != OWNER_ASSERTED:
        return QUARANTINED
    if item.type != EPISODIC and item.trust == EXTERNAL_UNTRUSTED:
        return QUARANTINED
    return ACTIVE


def outranks(trust: str, other: str) -> bool:
    return _RANK[trust] > _RANK[other]


def may_supersede(trust: str, other: str) -> bool:
    """May a new fact of `trust` replace a different one of `other`? A more trusted one may, and a
    person may change their own mind. Anything else is a contradiction for the owner to settle."""
    return outranks(trust, other) or (trust == other and trust in (OWNER_ASSERTED, USER_STATED))


@dataclass(frozen=True)
class Item:
    id: str
    scope: str
    person: str | None
    agent: str | None
    session_id: str | None
    type: str
    subject: str | None
    predicate: str | None
    content: str
    content_hash: str
    trust: str
    source_kind: str
    source_ref: str | None
    written_by: str | None
    root_id: str
    supersedes_id: str | None
    state: str
    created_at: datetime
    valid_from: datetime
    valid_to: datetime | None
    confirmed_at: datetime | None


@dataclass(frozen=True)
class Reader:
    """Who reads during a run: the role, and the person and session the run works for."""

    agent: str
    person: str | None = None
    session_id: str | None = None


@dataclass(frozen=True)
class Grant:
    id: str
    grantor: str
    grantee: str
    scope_filter: dict          # {"agent": whose items, "type": one type; absent for all}
    owner_approved: bool
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None

    def state(self, now: datetime) -> str:
        if self.revoked_at is not None:
            return "revoked"
        return "expired" if now >= self.expires_at else "active"
