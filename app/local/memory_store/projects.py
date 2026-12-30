"""What one project remembers (scope `project`, migration 042). Read in that project's sessions and on its page, and nowhere
else: no other project, no role, and no conversation outside is given an item. One exception, by name: "what do we know
about <project>?" is answered from it (recall.py).

The rules are those of store.py: the trust comes from where the words came from, a contradiction is a version or a conflict
and never a blend, and each read and change leaves an event without words. Added here:

    recall_in      the few items for a question, with what the person said about themselves
    learn          what was drawn from a session, together with the mark that the session was read
    to_forget      the items unused for longest, when a project is nearly full. Nothing goes by itself
    summary        the items as a few sentences. Code puts them together, so what was forgotten is never still in it
    empty          all of it goes, in the caller's transaction
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import datetime

from app.local import epoch
from app.local.memory_store import forgetting
from app.local.memory_store import records as r
from app.local.memory_store.recall import COMMON
from app.local.memory_store.store import (
    _EMPTIED,
    _ITEM,
    _STATED,
    OF_PROJECT,
    MemoryStore,
    _item,
    _rows,
)

log = logging.getLogger("app.local.memory.projects")

IN_USE = f"deleted_at IS NULL AND state = 'active' AND {OF_PROJECT}"

# How close an item has to be. A search by meaning always finds something.
LEAST = 0.6                     # of the embedding model in use, as for a reply (recall.MIN_SIMILARITY)
SHARE = 1 / 3                   # of the question's telling words

# A question for a kind of item: "what did we decide?" has no word that a decision has.
_ASKS = {
    r.DECISION: re.compile(r"\b(?:decid\w*|decisions?|agreed?|chose|chosen|settled)\b", re.IGNORECASE),
    r.PREFERENCE: re.compile(r"\bprefer\w*\b", re.IGNORECASE),
    r.QUESTION: re.compile(r"\b(?:still open|open (?:questions?|points?|issues?)|unanswered|not (?:yet )?(?:clear|known))\b", re.IGNORECASE),
}
_ASKS_ALL = re.compile(r"\b(?:what do (?:we|you|i) (?:know|remember)|where (?:are|do) we stand|catch me up|bring me up to date"
                       r"|(?:sum(?:mari[sz]e)?(?: up)?|summary of|overview of|state of) (?:this|the) project)\b", re.IGNORECASE)
# The words of such a question itself, as the database's stemmer writes them.
_OF_THE_ASKING = frozenset("decid decis agre chose chosen settl prefer open question point issu unansw clear known project stand catch bring date sum summar summari"
                           " overview state far".split())
_KIND_ONLY = 0.35               # what an item counts that was asked for by its kind alone


def wanted_kinds(question: str) -> tuple[str, ...]:
    if _ASKS_ALL.search(question):
        return r.KINDS
    return tuple(k for k, words in _ASKS.items() if words.search(question))


class ProjectMemory(MemoryStore):
    async def recall_in(self, project: str, question: str, *, vector: Sequence[float] | None = None, model: str | None = None,
                        own: bool = True) -> list[r.Item]:
        """What an answer in this project may be given: at most MAX_ITEMS and MAX_TOKENS of the project's items and, with
        `own`, of what the person stated about themselves, ranked together by closeness, trust and age."""
        now, kinds = self._clock(), wanted_kinds(question)
        words = [w for w in await self.lexemes(question) if w not in COMMON and w not in _OF_THE_ASKING]
        async with self._pool.connection() as conn, conn.transaction():
            found: list[tuple[r.Item, float]] = []
            for where in (IN_USE, f"{_STATED} AND type <> 'pinned_profile'")[: 2 if own else 1]:
                params = {"project": project, "limit": r.CANDIDATES}
                found += [(i, share) for i, share in await self._by_words(conn, where, params, words) if share >= SHARE]
                if vector is not None:
                    found += [(i, near) for i, near in await self._by_meaning(conn, where, params, vector, model) if near >= LEAST]
            if kinds and not words:
                found += [(i, _KIND_ONLY) for i in await self._select(conn, f"{IN_USE} AND kind = ANY(%(kinds)s)",
                                                                      {"project": project, "kinds": list(kinds), "limit": r.CANDIDATES})]
            items = r.choose(found, now)
            if items:
                await conn.execute("UPDATE memory_items SET used_at = %s WHERE id = ANY(%s) AND scope = 'project'", (now, [i.id for i in items]))
                await self._event(conn, r.ENGINE, "read", [i.id for i in items], now)
        return items

    async def named(self, name: str) -> tuple[str, str] | None:
        """(id, name) of the one project of this name that is not archived."""
        async with self._pool.connection() as conn:
            found = await _rows(conn, "SELECT id, name FROM projects WHERE lower(name) = lower(%s) AND archived_at IS NULL LIMIT 2", (name.strip(),))
        return found[0] if len(found) == 1 else None

    # ── on its page ──────────────────────────────────────────────────────────

    async def counts(self, project: str) -> dict[str, int]:
        """In use, by kind, and `waiting` for the person: quarantined or in conflict."""
        async with self._pool.connection() as conn:
            found = await _rows(conn, "SELECT CASE WHEN state = 'active' THEN kind ELSE 'waiting' END, count(*) FROM memory_items"
                                      f" WHERE deleted_at IS NULL AND state <> 'superseded' AND {OF_PROJECT} GROUP BY 1", {"project": project})
        return dict.fromkeys((*r.KINDS, "waiting"), 0) | dict(found)

    async def newest(self, project: str, kind: str, limit: int) -> list[r.Item]:
        """What was stated or confirmed first, then what was inferred; the newest of each first."""
        async with self._pool.connection() as conn:
            found = await _rows(conn, f"SELECT {_ITEM} FROM memory_items WHERE {IN_USE} AND kind = %(kind)s"
                                      " ORDER BY trust = 'agent_inferred', created_at DESC, id LIMIT %(limit)s", {"project": project, "kind": kind, "limit": limit})
        return [_item(row) for row in found]

    async def summary(self, project: str) -> str:
        """At most three of each kind, in the words that are stored."""
        parts = []
        for kind, lead in ((r.DECISION, "Decided"), (r.FACT, "Known"), (r.PREFERENCE, "Preferred"), (r.QUESTION, "Still open")):
            if items := await self.newest(project, kind, 3):
                parts.append(f"{lead}: " + "; ".join(" ".join(i.content.split()).rstrip(".;") for i in items) + ".")
        return "\n".join(parts)

    async def to_forget(self, project: str, limit: int = 10) -> list[r.Item]:
        """Nothing until a project is nearly full. What nobody confirmed comes before what the person said."""
        async with self._pool.connection() as conn:
            ((count,),) = await _rows(conn, f"SELECT count(*) FROM memory_items WHERE {IN_USE}", {"project": project})
            if count < r.PROJECT_NEARLY:
                return []
            found = await _rows(conn, f"SELECT {_ITEM} FROM memory_items WHERE {IN_USE}"
                                      " ORDER BY trust = 'agent_inferred' DESC, coalesce(used_at, created_at), id LIMIT %(limit)s", {"project": project, "limit": limit})
        return [_item(row) for row in found]

    async def keep(self, project: str, item_id: str) -> bool:
        """The person keeps what was proposed for forgetting: it counts as used now."""
        async with self._pool.connection() as conn, conn.transaction():
            item = await self._by_id(conn, item_id)
            if item is None or item.project_id != project:
                return False
            await conn.execute("UPDATE memory_items SET used_at = %s WHERE id = %s", (self._clock(), item.id))
        return True

    async def forget_all(self, project: str) -> int:
        """All it remembers, in one transaction. Its conversations stay in the history, and none of them is read again."""
        async def work() -> list[str]:
            with epoch.forgetting():
                async with self._pool.connection() as conn, conn.transaction():
                    await self._lock(conn)
                    gone = await self.empty(conn, project, self._clock())
                    purge = await forgetting.whole_project(conn, gone, project) if gone else None
                if purge is not None:
                    await self._tell_open(purge)
            return gone
        gone = await self._to_its_end(work())
        if gone:
            self._changed(gone[0])
        return len(gone)

    async def empty(self, conn, project: str, now: datetime) -> list[str]:
        """Every item and every version of it: the words are gone when the caller's transaction ends."""
        found = await _rows(conn, f"UPDATE memory_items SET {_EMPTIED}, deleted_at = %(now)s WHERE deleted_at IS NULL AND {OF_PROJECT} RETURNING id",
                            {"project": project, "now": now})
        gone = [str(row[0]) for row in found]
        if gone:
            await self._event(conn, r.OWNER, "delete", gone, now)
            log.info("memory: a project's items forgotten versions=%d", len(gone))
        return gone

    # ── what a session leaves ────────────────────────────────────────────────

    async def learn(self, project: str, runs: Sequence[str], items: Sequence[r.NewItem], answered: Sequence[str] = (), only_if: int | None = None) -> int:
        """Keeps what was drawn from these questions and marks them read, together: an engine that stops in between reads the
        session again and has nothing twice. Nothing is kept when the person turned learning off, deleted the session or
        archived the project meanwhile. `answered`: open questions that this session answered; they are open no more.
        Returns how many items were stored."""
        now, changed = self._clock(), []
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            await self._still(conn, only_if)
            if not await _rows(conn, "SELECT 1 FROM projects WHERE id = %s AND learns AND archived_at IS NULL FOR SHARE", (project,)):
                return 0
            read = await _rows(conn, "UPDATE ask_runs SET learned_at = %s WHERE id = ANY(%s::uuid[]) AND project_id = %s AND learned_at IS NULL RETURNING id",
                               (now, list(runs), project))
            if not read:
                return 0
            here = await self._select(conn, IN_USE, {"project": project, "limit": 2 * r.PROJECT_ITEMS})
            for question in here:
                if question.id in answered and question.kind == r.QUESTION and question.trust == r.AGENT_INFERRED:
                    await self._supersede(conn, [question], now)
                    changed.append(question.id)
            count = len(here) - len(changed)
            for new in items:
                if any(r.same_words(i.content, new.content) for i in here):
                    continue
                if count >= r.PROJECT_ITEMS:
                    log.info("memory: a project is full, nothing more is learned in it")
                    break
                item, _, stored = await self._keep(conn, new, False, now)
                if stored:
                    here.append(item)
                    changed.append(item.id)
                    count += 1
        for item_id in changed:
            self._changed(item_id)
        return len(changed)
