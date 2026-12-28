"""What a remembered item, a grant and a memory event are, and the rules on trust (ADR 0006).

Pure: no database and no clock. app/local/memory_store/store.py applies these rules to rows.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable, Sequence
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
SOURCE_CONSOLIDATION = "consolidation"      # what the engine drew from episodes at night
SOURCE_DERIVED = "derived"  # what a role concluded in a run that had read untrusted content
SOURCE_BOOKS = "books"
# Kinds that hold the person's private content: a run that reads such an item has read it too
# (VOX-AGT-005 item 9).
PRIVATE_SOURCES = frozenset({"mail", "calendar", "reminder", "apple", SOURCE_BOOKS, SOURCE_DERIVED})

# Every kind that is not here (a tool, a mail, a calendar, a web page, a kind nobody thought of) came
# from outside and is untrusted.
_TRUST_BY_SOURCE = {OWNER: OWNER_ASSERTED, SOURCE_TURN: USER_STATED, SOURCE_AGENT: AGENT_INFERRED,
                    SOURCE_CONSOLIDATION: AGENT_INFERRED}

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
        if self.source_kind == SOURCE_BOOKS:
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

    @property
    def introduced(self) -> str:
        """The item for a role, with whom it is about when the engine knows, who said it and when
        (VOX-AGT-023 item 7). The sentence itself says the rest: "I" in it is the person."""
        about = "the household" if self.scope == TENANT else self.subject if self.subject not in (None, "note", "me") else None
        who = {OWNER: "the person wrote it", SOURCE_TURN: "the person said it", SOURCE_AGENT: f"the {self.written_by} concluded it",
               SOURCE_CONSOLIDATION: "drawn from earlier notes"}.get(self.source_kind, f"from {self.source_kind}")
        if self.confirmed_at is not None:
            who += ", the person confirmed it"
        return f"[{f'about {about}; ' if about else ''}{who}, {self.created_at:%Y-%m-%d}] {self.content}"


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


# ── what a model call is given (ADR 0006, read path) ─────────────────────────
#
# Constants, so the most a model is given never grows with what is stored.

MAX_PINNED_BLOCKS = 3
MAX_PINNED_CHARS = 1000
MAX_ITEMS = 8
MAX_TOKENS = 1500
CANDIDATES = 20                 # what a search takes into ranking

_CHARS_PER_TOKEN = 3            # fewer than English has, so the estimate errs on the short side
_TRUST_WEIGHT = {OWNER_ASSERTED: 1.0, USER_STATED: 0.95, AGENT_INFERRED: 0.8, EXTERNAL_UNTRUSTED: 0.5}
_AGE_DAYS = 90


def tokens(text: str) -> int:
    return math.ceil(len(text) / _CHARS_PER_TOKEN)


def score(similarity: float, item: Item, now: datetime) -> float:
    """Similarity, times a weight for trust, times a factor for age that falls from 1 to a half."""
    days = max(0.0, (now - item.created_at).total_seconds() / 86400)
    return max(0.0, similarity) * _TRUST_WEIGHT[item.trust] * (0.5 + 0.5 * math.exp(-days / _AGE_DAYS))


def choose(found: Iterable[tuple[Item, float]], now: datetime) -> list[Item]:
    """The best of what a search found, within the caps. An item that does not fit is left out whole."""
    best: dict[str, tuple[Item, float]] = {}
    for item, similarity in found:
        if item.id not in best or similarity > best[item.id][1]:
            best[item.id] = (item, similarity)
    chosen, left = [], MAX_TOKENS
    for item, _ in sorted(best.values(), key=lambda pair: (-score(pair[1], pair[0], now), pair[0].id)):
        if len(chosen) == MAX_ITEMS:
            break
        if (cost := tokens(item.content)) <= left:
            chosen.append(item)
            left -= cost
    return chosen


def pinned_blocks(items: Sequence[Item]) -> tuple[str, ...]:
    """The pinned profile, newest first, cut to its caps."""
    blocks, left = [], MAX_PINNED_CHARS
    for item in items[:MAX_PINNED_BLOCKS]:
        if text := item.content[:left].strip():
            blocks.append(text)
            left -= len(text)
    return tuple(blocks)


@dataclass(frozen=True)
class Recall:
    """What one model call may be given. `untrusted` came from outside and goes before a model only
    inside the marked block (app/local/turns/untrusted.py), each with its source; the caller wraps
    it, once. `private` says an item came from the person's mail, calendar, reminders or books."""

    pinned: tuple[str, ...] = ()
    trusted: tuple[Item, ...] = ()
    untrusted: tuple[Item, ...] = ()
    found: int = 0                  # what the search brought back, before the choice
    available: bool = True          # False: the store did not answer, and the run goes on without
    event_id: str | None = None

    @property
    def private(self) -> bool:
        return any(i.source_kind in PRIVATE_SOURCES for i in (*self.trusted, *self.untrusted))


@dataclass(frozen=True)
class Use:
    """One decision on memory, for an answer or a step of a run: identifiers and codes only."""

    agent: str                      # the role, or `engine` for an answer in a conversation
    looked: bool
    rule: str
    found: int = 0
    item_ids: tuple[str, ...] = ()
    session_id: str | None = None
    turn_id: str | None = None
    run_id: str | None = None
    at: datetime | None = None


# ── near duplicates ──────────────────────────────────────────────────────────

NEAR_DUPLICATE = 0.95           # cosine similarity

_TELLING = re.compile(r"\d+|\b(?:not|no|never|none|without|cannot)\b|n't\b|(?<=[a-z,;] )[A-Z]\w+")


def same_telling_words(a: str, b: str) -> bool:
    """Two sentences can be close in meaning and differ in the one word that matters. A number, a
    negation or a name that only one of them has makes them two."""
    return sorted(_TELLING.findall(a)) == sorted(_TELLING.findall(b))


# ── keeping and forgetting ───────────────────────────────────────────────────

EPISODE_DAYS = 90
UNTRUSTED_DAYS = 30
SESSION_DAYS = 7
USE_DAYS = 90
CONFIRMATIONS_NEEDED = 2        # how often later episodes must give a drawn fact again
