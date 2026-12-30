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
PROJECT = "project"         # one project's own: read in its sessions, never outside them (projects.py)
SCOPES = (PERSON, TENANT, AGENT, SHARED, SESSION, PROJECT)

FACT, DECISION, PREFERENCE, QUESTION = "fact", "decision", "preference", "question"
KINDS = (FACT, DECISION, PREFERENCE, QUESTION)      # of the items of a project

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
SOURCE_SESSION = "session"  # what the engine drew from the person's words in a session with Ask, in a project or outside
SOURCE_DERIVED = "derived"  # what a role concluded in a run that had read untrusted content
SOURCE_BOOKS = "books"
# Kinds that hold the person's private content: a run that reads such an item has read it too
# (VOX-AGT-005 item 9).
PRIVATE_SOURCES = frozenset({"mail", "calendar", "reminder", "apple", SOURCE_BOOKS, SOURCE_DERIVED})

# Every kind that is not here (a tool, a mail, a calendar, a web page, a kind nobody thought of) came
# from outside and is untrusted.
_TRUST_BY_SOURCE = {OWNER: OWNER_ASSERTED, SOURCE_TURN: USER_STATED, SOURCE_AGENT: AGENT_INFERRED,
                    SOURCE_CONSOLIDATION: AGENT_INFERRED, SOURCE_SESSION: AGENT_INFERRED}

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
    project_id: str | None = None
    kind: str | None = None             # one of KINDS, for the scope project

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
        if (self.scope == PROJECT) != (self.project_id is not None) or (self.scope == PROJECT) != (self.kind in KINDS):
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


def is_proposal(item: Item) -> bool:
    """What Vox noticed in Ask and asks about. Nothing uses it before the person's yes."""
    return item.scope == PERSON and item.source_kind == SOURCE_SESSION and item.state == QUARANTINED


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
    project_id: str | None = None
    kind: str | None = None
    used_at: datetime | None = None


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
    available: bool = True          # False: the store did not answer, and the run goes on without
    event_id: str | None = None

    @property
    def private(self) -> bool:
        return any(i.source_kind in PRIVATE_SOURCES for i in (*self.trusted, *self.untrusted))


# ── near duplicates ──────────────────────────────────────────────────────────

NEAR_DUPLICATE = 0.95           # cosine similarity

_TELLING = re.compile(r"\d+|\b(?:not|no|never|none|without|cannot)\b|n't\b|(?<=[a-z,;] )[A-Z]\w+")


def same_telling_words(a: str, b: str) -> bool:
    """Two sentences can be close in meaning and differ in the one word that matters. A number, a
    negation or a name that only one of them has makes them two."""
    return sorted(_TELLING.findall(a)) == sorted(_TELLING.findall(b))


# ── one value of the same thing ──────────────────────────────────────────────
#
# "The launch is on 3 March" and "The launch is on 10 March" are about one thing, and no model has to name it. Looked at in
# the memory of a project only, where a model and a rule give the same fact different subjects.

_SAYS = re.compile(r"\b(?:is|are|was|were|costs?|starts?|begins?|ends?|opens?|closes?|takes?|has|have|needs?|lasts?|weighs?|will be)\b", re.IGNORECASE)
_VALUE = re.compile(r"\d+(?:[.,:]\d+)*|\b(?:january|february|march|april|may|june|july|august|september|october|november|december"
                    r"|(?:mon|tues|wednes|thurs|fri|satur|sun)day|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b", re.IGNORECASE)
_NAME_ONLY = re.compile(r"(?:[A-Z][\w'-]+)(?: [A-Z][\w'-]+){0,3}")
_NOT = re.compile(r"\b(?:not|no|never|cannot)\b|n't\b", re.IGNORECASE)
_LITTLE = frozenset("the a an our my their its this that on at in for of to by about now".split())


def _said(content: str) -> tuple[frozenset[str], str] | None:
    """(the words of what it is about, what is said of it); None when the sentence has no such form."""
    m = _SAYS.search(content)
    if m is None:
        return None
    about = frozenset(re.findall(r"\w+", content[:m.start()].casefold())) - _LITTLE
    return (about, content[m.start():].strip(" .!")) if about else None


def has_not(content: str) -> bool:
    return _NOT.search(content) is not None


def other_value(a: str, b: str) -> bool:
    """Two sentences say something else about the same thing: another number, day or name, or a no in place of a yes."""
    x, y = _said(a), _said(b)
    if x is None or y is None or x[0] != y[0]:
        return False
    after = [t[1].split(None, 1)[1] if " " in t[1] else "" for t in (x, y)]
    if all(_NAME_ONLY.fullmatch(t) for t in after):
        return after[0].casefold() != after[1].casefold()
    values = [sorted(v.casefold() for v in _VALUE.findall(t[1])) for t in (x, y)]
    rest = [frozenset(re.findall(r"\w+", _NOT.sub(" ", _VALUE.sub(" ", t[1])).casefold())) - _LITTLE for t in (x, y)]
    alike = len(rest[0] & rest[1]) >= 0.6 * max(len(rest[0] | rest[1]), 1)
    if has_not(a) != has_not(b):
        return alike and values[0] == values[1]
    return alike and all(values) and values[0] != values[1]


# "My mascot is a heron" says what the mascot is, and it is one thing at a time. A person is many things at once, a nurse and a mother, so for
# somebody only a word such as "now" says that the older one is over.
_IS_A = re.compile(r"^(?:my|our)\s+(?P<what>[^,;.?!]{2,60}?)\s+(?:is|are)\s+(?:now\s+)?(?P<value>(?:a|an|the|called|named)\s+\S.*?)[\s.!]*$", re.I)
_SOMEBODY = re.compile(r"\b(?:sisters?|brothers?|mother|father|mum|mom|dad|parents?|sons?|daughters?|wife|husband|partner|boyfriend|girlfriend|uncle|aunt|cousins?|nephew|niece"
                       r"|grand\w+|friends?|neighbou?rs?|boss|colleagues?|doctor|dentist|teacher|coach|kids?|child(?:ren)?|dogs?|cats?|pets?)$", re.I)
_CHANGED = re.compile(r"\b(?:now|these days|instead|no longer|any ?more)\b", re.I)


def says_what_it_is(content: str) -> bool:
    return _IS_A.match(content) is not None


def replaces(new: str, old: str) -> bool:
    """Whether the person's newer sentence says that the same thing of theirs is something else."""
    a, b = _IS_A.match(new), _IS_A.match(old)
    if a is None or b is None or a["what"].casefold() != b["what"].casefold():
        return False
    if _SOMEBODY.search(a["what"]) and not _CHANGED.search(new):
        return False
    return _CHANGED.sub("", a["value"]).split() != _CHANGED.sub("", b["value"]).split()


def same_words(a: str, b: str) -> bool:
    """One sentence and a copy of it that differs in small words: found without an embedding."""
    x, y = (frozenset(re.findall(r"\w+", t.casefold())) - _LITTLE for t in (a, b))
    return len(x & y) >= 0.85 * max(len(x | y), 1) and same_telling_words(a, b)


_ENDING = re.compile(r"(?:ings?|ed|es|s)$")
_SAYS_NOTHING = _LITTLE | frozenset("i my we you it is are was am be do does very really usually or".split())


def digest_of(content: str) -> str:
    """A sentence as a digest that is the same for the same words in another order, with other endings or small words. What
    the person said no to is kept as this and not as words. A no in the sentence makes it another one."""
    words = {_ENDING.sub("", w) if len(w) > 4 else w for w in re.findall(r"\w+", content.casefold()) if w not in _SAYS_NOTHING}
    return hashlib.sha256(f"{has_not(content)}|{' '.join(sorted(words))}".encode()).hexdigest()


# ── keeping and forgetting ───────────────────────────────────────────────────

EPISODE_DAYS = 90
UNTRUSTED_DAYS = 30
SESSION_DAYS = 7
USE_DAYS = 90                   # which answer used which item (uses.py)
PROPOSAL_DAYS = 30              # what Vox noticed and nobody answered
# A proposal to the person, in the words of the database (noticed.py).
PROPOSED = "deleted_at IS NULL AND scope = 'person' AND source_kind = 'session' AND state = 'quarantined'"
CONFIRMATIONS_NEEDED = 2        # how often later episodes must give a drawn fact again
PROJECT_ITEMS = 300             # with so many in use, a project learns nothing more by itself
PROJECT_NEARLY = 270            # from here the ones unused for longest are proposed for forgetting
