"""A session that is over leaves a few things in its project's memory.

    a session is quiet for QUIET -> what the person stated in it is taken out by rule -> the local model proposes notes ->
    code keeps a note only when it rests on the person's own words and the scan finds nothing -> stored with the session as
    its source, trust agent_inferred, in one transaction with the mark that these questions were read

What a session is made of decides what may be learned from it:

  the person's messages    facts, decisions, preferences. The only thing a note may rest on
  the answers              nothing. They are made of files, books and web pages. The model is not even shown them: with an
                           answer beside it, it noted what the answer said
  what was not found       an open question of the project, until a later session answers it

A session in which the person states nothing asks no model. With the models off or away the session stays unread, and is
read when they are back. The mark is in the database, so a restart loses nothing and repeats nothing.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.rows import dict_row

from app.local import tenancy
from app.local.agents.models import ModelFailed
from app.local.ask import prompts
from app.local.ask.models import TASK, Models
from app.local.ask.nodes import NOT_FOUND, NOTHING
from app.local.ask.offline import overlap, terms
from app.local.memory_store import records as r
from app.local.memory_store import service
from app.local.memory_store.projects import ProjectMemory
from app.local.memory_store.scan import scan
from app.local.memory_store.voice import match_forget, match_remember
from app.local.observability import trace as traces
from app.local.tools.network import product_mode
from app.local.voice import replying

log = logging.getLogger("app.local.projects.learning")

MODES = ("personal", "ideascribe")
QUIET = timedelta(minutes=10)       # without a question for so long, a session is over. A later question is read later
AWAY_S = 900                        # a model that did not answer is asked again after this
SESSIONS_AT_ONCE = 5
MODEL_TIMEOUT_S = 120
MOST_NOTES, MOST_OPEN = 5, 2        # from one session
MOST_QUESTIONS = 20                 # of one session, read together: the newest
SAID_CHARS = 1200

_KINDS = (r.FACT, r.DECISION, r.PREFERENCE)


@dataclass(frozen=True)
class Note:
    """One line of the model. Nothing in it is trusted: kept() looks at each."""

    kind: str
    about: str
    which: str
    text: str
    messages: tuple[int, ...] = ()


def notes_in(text: str) -> list[Note]:
    """The lines that can be read (ask/prompts/learn). Anything else a model writes is no note."""
    out = []
    for line in text.replace("```", "\n").splitlines():
        cells = [c.strip().strip("*") for c in re.sub(r"^\s*(?:[-*]|\d[.)])\s+", "", line).split("|")]
        if len(cells) >= 4 and cells[3]:
            out.append(Note(cells[0], cells[1][:80], cells[2][:60], cells[3][:300], tuple(int(n) for n in re.findall(r"\d{1,2}", " ".join(cells[4:])))))
    return out[:12]


@dataclass(frozen=True)
class Said:
    """One question of a session: what the person stated in it, and what came of it."""

    run: str
    question: str
    stated: tuple[str, ...]
    open: tuple[str, ...]           # parts that nothing was found for
    answered: bool


# ── what the person stated ───────────────────────────────────────────────────

_ASKS = re.compile(r"^(?:and |so |but |ok(?:ay)?,? |then )*(?:what|who|whom|whose|when|where|which|why|how|do(?! not\b)|does|did|is|are|was|were|can|could|will|would|should|shall|may|might"
                   r"|has|have|had|am|tell me|show me|find|list|give me|explain|compare|sum(?:marize)?|write|draft|make|help me|please)\b", re.IGNORECASE)
_UNSURE = re.compile(r"\b(?:if|suppose|supposing|assum\w+|imagine|maybe|perhaps|might|could|would|whether|not sure|what about|considering|thinking (?:of|about))\b", re.IGNORECASE)


def stated(question: str) -> tuple[str, ...]:
    """The sentences that state something. Of a question only a part that stands by itself counts: "we picked the blue one,
    what does it cost?". What is asked, supposed or ordered states nothing, and "remember that ..." was kept already."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", question):
        parts = re.split(r"[,;:]\s+", sentence) if sentence.rstrip().endswith("?") else [sentence]
        for part in parts:
            text = re.sub(r"^(?:given that|since|because|now that|as|and|so|but)\s+", "", part.strip(" .!?"), flags=re.IGNORECASE)
            if (len(terms(text)) >= 2 and not part.rstrip().endswith("?") and not _ASKS.match(text) and not _UNSURE.search(text)
                    and match_remember(part) is None and match_forget(part) is None):
                out.append(text)
    return tuple(out)


def as_told(session: Sequence[Said]) -> str:
    """What the model is given: the person's statements, by message. What looks like an order or a secret is left out."""
    said = [(n, [t for t in s.stated if scan(t) is None]) for n, s in enumerate(session, 1)]
    return "\n".join(f"{n}. {'. '.join(stated)}."[:SAID_CHARS] for n, stated in said if stated)


def said_in(row: dict) -> Said:
    question, answer, checks = row["question"], row["answer"] or "", row["checks"] or {}
    answered = bool(checks.get("answered")) and answer != NOT_FOUND
    unfound = list(row["gaps"] or [])
    if answer in (NOT_FOUND, NOTHING) and question.rstrip().endswith("?") and len(question) <= 200:
        unfound = [question]
    # A part is in the plan's words. It is kept only when the person asked for it: one word asks nothing, and what they
    # stated themselves in the same breath is no question.
    told = " ".join(stated(question))
    unfound = [" ".join(g.split()) for g in unfound if len(terms(g)) > 1 and overlap(g, question) >= 0.5 and overlap(g, told) < 0.6 and scan(g) is None]
    return Said(str(row["id"]), question, stated(question), tuple(unfound[:MOST_OPEN]), answered)


# ── what is kept of the model's notes ────────────────────────────────────────

_NAME_OR_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*|(?<=[a-z,;:] )[A-Z][\w'-]+")
_FILLER = frozenset(t for w in "person people project user they team we decided decision agreed chose picked prefers prefer preference wants likes will uses using their"
                               .split() for t in terms(w))


# "We take the second one" says nothing the next time.
_POINTS_AWAY = re.compile(r"^(?:it|that|this|these|those|they|he|she)\b|\b(?:the|that|this) (?:(?:first|second|third|fourth|fifth|last|next|other|same|\w+er) )?ones?\b", re.IGNORECASE)


def points_away(note: str) -> bool:
    return _POINTS_AWAY.search(note) is not None


def rests_on(note: str, statements: Sequence[str]) -> bool:
    """Whether the note says what the person said: its words are theirs, each number and name is, and a no stays a no."""
    words = {t for t in terms(note) if t not in _FILLER}
    if not words or not statements:
        return False

    def share(statement: str) -> float:         # of words that are stemmed already: a second time "meeting" would lose its end
        return len(words & set(terms(statement))) / len(words)
    best = max(statements, key=share)
    everything = " ".join(statements).casefold()
    return (share(best) >= 0.6 and all(v.casefold() in everything for v in _NAME_OR_NUMBER.findall(note))
            and r.has_not(note) == r.has_not(best))


def kept(notes: Sequence[Note], session: Sequence[Said], project: str, thread: str) -> list[r.NewItem]:
    out: list[r.NewItem] = []
    for note in notes:
        named = [s for n in note.messages if 0 < n <= len(session) for s in session[n - 1].stated]
        text = " ".join(note.text.split())
        text = text[:1].upper() + text[1:]
        kind = note.kind.strip().casefold()
        if (kind not in _KINDS or not text or points_away(text) or not rests_on(text, named or [s for said in session for s in said.stated])
                or scan(f"{note.about} {note.which} {text}") is not None or any(r.same_words(text, o.content) for o in out)):
            continue
        out.append(_item(project, thread, kind, text, note.about or "note", note.which or kind))
    return out[:MOST_NOTES]


def _item(project: str, thread: str, kind: str, text: str, about: str, which: str) -> r.NewItem:
    return r.NewItem(scope=r.PROJECT, project_id=project, type=r.SEMANTIC, kind=kind, content=text, source_kind=r.SOURCE_SESSION, source_ref=thread,
                     subject=about, predicate=which)


def open_questions(session: Sequence[Said], project: str, thread: str) -> list[r.NewItem]:
    found = list(dict.fromkeys(q for s in session for q in s.open if not any(_answers(later, q) for later in session)))
    # The subject is the question itself: two open questions never contradict each other.
    return [_item(project, thread, r.QUESTION, q[0].upper() + q[1:], q, "open") for q in found[:MOST_OPEN]]


def _answers(said: Said, question: str) -> bool:
    return said.answered and overlap(question, said.question) >= 0.7 and not any(overlap(question, g) >= 0.7 for g in said.open)


# ── one session ──────────────────────────────────────────────────────────────


async def rows(app, sql: str, params=()) -> list[dict]:
    async with app.state.store.pool.connection() as conn:
        conn.row_factory = dict_row
        return await (await conn.execute(sql, params)).fetchall()


async def over(app, now: datetime) -> list[dict]:
    """The sessions that are over and have questions nobody read, the oldest first."""
    return await rows(app, "SELECT r.project_id, r.thread_id FROM ask_runs r JOIN projects p ON p.id = r.project_id"
                           " WHERE r.learned_at IS NULL AND NOT r.left_out AND p.learns AND p.archived_at IS NULL GROUP BY 1, 2"
                           " HAVING max(greatest(r.created_at, r.finished_at)) < %s ORDER BY max(r.created_at) LIMIT %s", (now - QUIET, SESSIONS_AT_ONCE))


async def read(app, project: str, thread: str, models: Models) -> int:
    """Reads one session and stores what it leaves. Raises ModelFailed when the model is not there: nothing was marked."""
    memory = ProjectMemory.for_app(app)
    epoch = await memory.epoch()
    found = await rows(app, "SELECT id, question, CASE WHEN answer_left_out THEN '' ELSE answer END AS answer, checks, gaps FROM ask_runs WHERE thread_id = %s AND project_id = %s AND learned_at IS NULL AND NOT left_out"
                           " ORDER BY created_at DESC, id LIMIT %s", (thread, project, MOST_QUESTIONS * 5))
    session = [said_in(row) for row in reversed(found[:MOST_QUESTIONS])]
    notes: list[Note] = []
    if as_told(session):
        notes = notes_in(await models.ask("learn", f"{prompts.get('learn')}{TASK}{as_told(session)}", timeout_s=MODEL_TIMEOUT_S))
    still = await memory.newest(project, r.QUESTION, 100)
    answered = [q.id for q in still if any(_answers(s, q.content) for s in session)]
    items = [*kept(notes, session, project, thread), *open_questions(session, project, thread)]
    stored = await memory.learn(project, [str(row["id"]) for row in found], items, answered, only_if=epoch)
    if stored:
        service.embed_soon(app)
    log.info("learning: read a session questions=%d notes=%d kept=%d", len(session), len(notes), stored)
    return stored


async def round_for_tenant(app, now: datetime | None = None, models: Models | None = None) -> int:
    """Every session of the tenant in scope that is over. How many were read."""
    models = models or Models(app, feature="memory_upkeep")
    if models.offline or product_mode(app) not in MODES:
        return 0
    done = 0
    for row in await over(app, now or datetime.now(UTC)):
        async with traces.job(app, "project_learning"):
            await read(app, row["project_id"], str(row["thread_id"]), models)
        done += 1
    return done


# ── the loop ─────────────────────────────────────────────────────────────────


class Learner:
    """One round after the other (`app.state.project_learner`; app/local/heartbeat/ says when). It gives way to a person who is talking. `also`: rounds that
    follow the one for projects (noticing.py)."""

    def __init__(self, app, also: Sequence[Callable[[Any], Awaitable[int]]] = ()) -> None:
        self._app, self._also = app, also
        self.failed = 0                 # people whose sessions could not be read in the last round
        self._now: tuple[str | None, asyncio.Task] | None = None
        self._away: dict[str | None, float] = {}

    async def stop(self) -> None:
        if self._now is not None:
            self._now[1].cancel()
            await asyncio.gather(self._now[1], return_exceptions=True)

    async def forget(self, tenant: str | None) -> None:
        """Their session that is being read is let go, before their data is erased."""
        if self._now is not None and self._now[0] == tenant:
            self._now[1].cancel()
            await asyncio.gather(self._now[1], return_exceptions=True)

    async def round(self) -> int:
        """How many sessions were read."""
        self.failed, read_now = 0, 0
        if not await replying.quiet(self._app, for_s=60, at_most_s=1):
            return 0
        pool = self._app.state.store.pool
        for tenant in await pool.provisioner.known_tenants() if pool.enforced else [None]:
            if self._away.get(tenant, 0) > time.monotonic():
                continue
            self._now = (tenant, asyncio.create_task(self._tenant(tenant)))
            try:
                await asyncio.wait([self._now[1]])
                read_now += 0 if self._now[1].cancelled() else self._now[1].result()
            finally:
                self._now[1].cancel()           # a round that ran out of time leaves nothing behind
                self._now = None
        return read_now

    async def _tenant(self, tenant: str | None) -> int:
        done = 0
        try:
            with tenancy.tenant_scope(tenant) if tenant is not None else contextlib.nullcontext():
                done += await round_for_tenant(self._app) or 0
                for more in self._also:
                    done += await more(self._app) or 0
        except ModelFailed as exc:
            self._away[tenant] = time.monotonic() + AWAY_S
            self.failed += 1
            log.warning("learning: the model did not answer code=%s", exc.code)
        except Exception as exc:  # noqa: BLE001 - one person's trouble is not the next one's
            self.failed += 1
            log.warning("learning: a session was not read error=%s", type(exc).__name__)
        return done
