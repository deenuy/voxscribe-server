"""The one place that reads and writes shared memory (migration 032, ADR 0006).

It enforces the rules whoever calls: the tenant boundary (the pool selects the tenant's schema), the
scopes and grants, the trust level taken from the kind of source, what waits for the owner, and what
may supersede what. Each method is one transaction that also writes its memory event, so nothing is
read or changed without one. An event and a log line hold identifiers, codes and digests, never a
remembered word. When an item changed, `memory.changed` goes out after the commit with its identifier.

Callers use app/local/memory_store/service.py, which adds the scan of a write (its answer is write()'s
required `flagged`) and the embeddings, and app/local/memory_store/upkeep.py, which runs expiry and
consolidation.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import Any

from app.local import cause, epoch, events, tenancy
from app.local.agents.roles import COORDINATOR, load_roles
from app.local.gate_records import input_digest
from app.local.memory_store import forgetting
from app.local.memory_store import records as r

log = logging.getLogger("app.local.memory")

_COLUMNS = tuple(f.name for f in fields(r.Item))
_ITEM = ", ".join(_COLUMNS)
_GRANT = ", ".join(f.name for f in fields(r.Grant))
_IDS = ("id", "root_id", "supersedes_id")

# What a role may read: the tenant's, its person's and its session's items, its own, and another
# role's when a grant in force covers them. A routine needs a grant the owner approved. Never a project's: that
# is said, though no scope below would let one in, because the index for everything else is used only then.
_READABLE = """
    deleted_at IS NULL AND state = 'active' AND scope <> 'project' AND (
        scope = 'tenant'
        OR (scope = 'person' AND person IS NOT DISTINCT FROM %(person)s)
        OR (scope = 'session' AND session_id = %(session_id)s)
        OR (scope IN ('agent', 'shared') AND (agent = %(agent)s OR EXISTS (
            SELECT 1 FROM memory_grants g
            WHERE g.grantee = %(agent)s AND g.revoked_at IS NULL AND g.expires_at > %(now)s
              AND g.scope_filter->>'agent' = memory_items.agent
              AND COALESCE(g.scope_filter->>'type', memory_items.type) = memory_items.type
              AND (memory_items.type <> 'procedural' OR g.owner_approved)))))
"""

# What the assistant itself may bring up in a conversation: what the person stated or confirmed about
# themselves or their household. Never a role's conclusion, never what came from outside.
# Also what Vox noticed in their own words and kept by itself, which only happens when they turned that on (noticed.py): such an
# item is active, concluded and from a session. One that still waits for their yes is quarantined and stays out.
_STATED = ("deleted_at IS NULL AND state = 'active' AND scope <> 'project'"
           " AND (trust IN ('user_stated', 'owner_asserted') OR (trust = 'agent_inferred' AND source_kind = 'session' AND scope = 'person'))"
           " AND ((scope = 'person' AND person IS NULL) OR scope = 'tenant')")

# No embedding of the model in use. Written as ranges, which the index on embedding_model answers;
# IS DISTINCT FROM would look at every row.
_NOT_EMBEDDED = "(embedding_model IS NULL OR embedding_model < %(model)s OR embedding_model > %(model)s)"

# What "forget that ..." may remove: outside a project, and in one.
_OF_PERSON = "scope IN ('person', 'tenant')"
OF_PROJECT = "scope = 'project' AND project_id = %(project)s"

# What a deleted or expired row keeps nothing of.
_EMPTIED = ("content = NULL, content_hash = NULL, embedding = NULL, embedding_model = NULL, subject = NULL,"
            " predicate = NULL, source_ref = NULL, cites = '{}'")

_PLACE = ("scope", "person", "agent", "session_id", "project_id", "type")
# Rows two items must share to be about the same thing.
_SAME_PLACE = ("deleted_at IS NULL AND scope = %(scope)s AND person IS NOT DISTINCT FROM %(person)s"
               " AND agent IS NOT DISTINCT FROM %(agent)s AND session_id IS NOT DISTINCT FROM %(session_id)s"
               " AND project_id IS NOT DISTINCT FROM %(project_id)s AND type = %(type)s")


def _now() -> datetime:
    return datetime.now(UTC)


async def _rows(conn, sql: str, params=()) -> list[tuple]:
    return await (await conn.execute(sql, params)).fetchall()


STATED, rows = _STATED, _rows
# Whoever holds something made from memory is told here when an item changed, and, with its words while they are still known,
# when one was forgotten (profile.py). Called after the change is in the database. A hook that fails costs only itself.
CHANGED: list[Callable[[str], None]] = []
FORGOTTEN: list[Callable[[r.Item], None]] = []
# The conversations that are open are cleaned before a forgetting returns (app/local/turns/live.py). Which answers were given an item a moment ago.
PURGE: list[Callable[[forgetting.Purge], Awaitable[None]]] = []
SEEN: list[Callable[[], dict]] = []


_TASKS: set[asyncio.Task] = set()


def _tell(hooks: list, about) -> None:
    for hook in list(hooks):
        try:
            hook(about)
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("memory: a hook failed error=%s", type(exc).__name__)


def _vector(values: Sequence[float]) -> str:
    return "[" + ",".join(map(repr, map(float, values))) + "]"


def _item(row) -> r.Item:
    values = dict(zip(_COLUMNS, row, strict=True))
    for name in _IDS:
        values[name] = str(values[name]) if values[name] is not None else None
    return r.Item(**values)


def _grant(row) -> r.Grant:
    return r.Grant(str(row[0]), *row[1:])


def _uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


class MemoryStore:
    def __init__(self, pool, *, clock: Callable[[], datetime] = _now,
                 publish: Callable[[str, dict], None] = events.publish) -> None:
        self._pool = pool
        self._clock = clock
        self._publish = publish

    @classmethod
    def for_app(cls, app) -> MemoryStore:
        return cls(app.state.store.pool, clock=getattr(app.state, "clock", None) or _now)

    # ── what agents do ───────────────────────────────────────────────────────

    async def write(self, new: r.NewItem, *, flagged: bool) -> r.Item:
        """write_with_event(), for a caller that does not need the event."""
        return (await self.write_with_event(new, flagged=flagged))[0]

    async def write_with_event(self, new: r.NewItem, *, flagged: bool) -> tuple[r.Item, str]:
        """Remember something. `flagged` is the scan's answer: True keeps the item from every role
        until the owner decides. Words already remembered in the same place are not stored twice. A
        fact that contradicts an active one supersedes it or is kept as a conflict (may_supersede)."""
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            item, event_id, changed = await self._keep(conn, new, flagged, self._clock())
        log.info("memory: write item=%s scope=%s type=%s trust=%s state=%s", item.id, item.scope, item.type,
                 item.trust, item.state)
        if changed:
            self._changed(item.id)
        return item, event_id

    async def _keep(self, conn, new: r.NewItem, flagged: bool, now: datetime) -> tuple[r.Item, str, bool]:
        """(the item, the event, whether anything was stored), inside the caller's transaction and lock."""
        place = {k: getattr(new, k) for k in _PLACE}
        if new.scope == r.PROJECT and not await _rows(conn, "SELECT 1 FROM projects WHERE id = %s FOR SHARE", (new.project_id,)):
            raise r.MemoryRefused("no_project")
        same = await self._first(
            conn, f"{_SAME_PLACE} AND content_hash = %(hash)s AND state <> 'superseded'"
                  " AND subject IS NOT DISTINCT FROM %(subject)s"
                  " AND predicate IS NOT DISTINCT FROM %(predicate)s",
            {**place, "hash": r.content_hash(new.content), "subject": new.subject,
             "predicate": new.predicate})
        state = r.first_state(new, flagged=flagged)
        if same is not None and not (state == r.ACTIVE and r.outranks(new.trust, same.trust)):
            item = same
        else:       # new words, or the same words from a more trusted source
            replaced = [same] if same is not None else []
            if state == r.ACTIVE:
                others = await self._rivals(conn, place, new.subject, new.predicate,
                                            but=same.id if same is not None else None, content=_value_of(new))
                if all(r.may_supersede(new.trust, other.trust) for other in others):
                    replaced += others
                else:
                    state, replaced = r.CONFLICT, []
            item = await self._insert(conn, {**place, "subject": new.subject, "predicate": new.predicate},
                                      content=new.content, trust=new.trust, source_kind=new.source_kind,
                                      source_ref=new.source_ref, written_by=new.written_by, state=state,
                                      kind=new.kind, replaces=replaced, now=now)
        actor = new.written_by or (r.OWNER if new.source_kind == r.OWNER else r.ENGINE)
        event_id = await self._event(conn, actor, "write", [item.id], now, content=item,
                                     source_kind=new.source_kind)
        return item, event_id, item is not same

    async def recall(self, reader: r.Reader, words: str, *, vector: Sequence[float] | None = None,
                     model: str | None = None) -> r.Recall:
        """What this role may be given for a question: its pinned blocks and the best matches, within
        the caps, with one read event that names them. Scope and grants are part of the query.

        With a `vector` of the question (made by `model`), items are found by meaning, and those that
        have no embedding of that model yet by their words. Without one, all are found by words."""
        now = self._clock()
        params = {"agent": reader.agent, "person": reader.person, "session_id": reader.session_id, "now": now,
                  "limit": r.CANDIDATES}
        async with self._pool.connection() as conn, conn.transaction():
            pinned = await self._select(conn, f"{_READABLE} AND type = 'pinned_profile'",
                                        {**params, "limit": r.MAX_PINNED_BLOCKS})
            searchable = f"{_READABLE} AND type <> 'pinned_profile'"
            ((lexemes,),) = await _rows(conn, "SELECT tsvector_to_array(to_tsvector('english', %s))", (words,))
            if vector is None:
                found = await self._by_words(conn, searchable, params, lexemes)
            else:
                # Those without an embedding first: one whose embedding lands between the two searches
                # is then found by both, where the other way round it would be found by neither.
                found = await self._by_words(conn, f"{searchable} AND {_NOT_EMBEDDED}",
                                             {**params, "model": model}, lexemes)
                found += await self._by_meaning(conn, searchable, params, vector, model)
            items = r.choose(found, now)
            event_id = await self._event(conn, reader.agent, "read",
                                         [i.id for i in (*pinned, *items)], now)
        return r.Recall(pinned=r.pinned_blocks(pinned), event_id=event_id,
                        trusted=tuple(i for i in items if i.trust != r.EXTERNAL_UNTRUSTED),
                        untrusted=tuple(i for i in items if i.trust == r.EXTERNAL_UNTRUSTED))

    async def has_stated(self) -> bool:
        async with self._pool.connection() as conn:
            return bool(await _rows(conn, f"SELECT 1 FROM memory_items WHERE {_STATED} LIMIT 1"))

    async def waits_for_the_owner(self, words: Sequence[str]) -> bool:
        """Whether something the person said, with all these words, is quarantined. Not what it says."""
        async with self._pool.connection() as conn:
            return bool(await _rows(
                conn, "SELECT 1 FROM memory_items WHERE deleted_at IS NULL AND state = 'quarantined' AND trust = 'user_stated' AND scope <> 'project'"
                      " AND tsvector_to_array(words) @> %s::text[] LIMIT 1", (list(words),)))

    async def lexemes(self, text: str) -> list[str]:
        """The words of `text` as the word search sees them, without those that carry no meaning."""
        async with self._pool.connection() as conn:
            ((found,),) = await _rows(conn, "SELECT tsvector_to_array(to_tsvector('english', %s))", (text,))
        return found

    async def stated(self, words: Sequence[str], *, vector: Sequence[float] | None = None, model: str | None = None,
                     least: float = 0.0, all_words: bool = False, share: float = 0.0, everything: bool = False, limit: int = 3) -> list[r.Item]:
        """What the person stated or confirmed, for the conversation itself (recall.py): the pinned
        blocks, then the items that hold one of `words` (or all of them) or are close in meaning to
        `vector`, best first. With `share`, only those that hold that share of `words` or are close, and
        no pinned block that has nothing to do with it. With `everything`, all of it, newest first. A read event names what was
        found; finding nothing leaves none."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            if everything:
                items = await self._select(conn, _STATED, {"limit": limit})
            else:
                params = {"limit": r.CANDIDATES}
                share = 1.0 if all_words else share
                pinned = [] if share else await self._select(
                    conn, f"{_STATED} AND type = 'pinned_profile'", {"limit": r.MAX_PINNED_BLOCKS})
                where = f"{_STATED} AND type <> 'pinned_profile'"
                found = await self._by_words(conn, where, params, words) if words else []
                found = [(item, has) for item, has in found if has >= share]
                if vector is not None:
                    found += [(i, near) for i, near in await self._by_meaning(conn, where, params, vector, model)
                              if near >= least]
                items = [*pinned, *r.choose(found, now)][:limit]
            if items:
                await self._event(conn, r.ENGINE, "read", [i.id for i in items], now)
        return items

    async def _by_meaning(self, conn, where: str, params: dict, vector: Sequence[float],
                          model: str | None) -> list[tuple[r.Item, float]]:
        query = (f"SELECT {_ITEM}, 1 - (embedding <=> %(vector)s::vector) FROM memory_items"
                 f" WHERE {where} AND embedding IS NOT NULL AND embedding_model = %(model)s"
                 " ORDER BY embedding <=> %(vector)s::vector LIMIT %(limit)s")
        params = {**params, "vector": _vector(vector), "model": model}
        # The index is walked on until enough readable items are found, up to pgvector's own bound.
        await conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
        rows = await _rows(conn, query, params)
        if len(rows) < params["limit"]:
            # Few items are readable here: the walk may have ended before it met them all, so every
            # readable item is compared instead.
            await conn.execute("SET LOCAL enable_indexscan = off")
            rows = await _rows(conn, query, params)
            await conn.execute("SET LOCAL enable_indexscan = on")
        return [(_item(row[:-1]), row[-1]) for row in rows]

    async def _by_words(self, conn, where: str, params: dict, lexemes: Sequence[str]) -> list[tuple[r.Item, float]]:
        """Items that share a word with the question; the similarity is the share of its words they have."""
        lexemes = list(lexemes)[:32]
        if not lexemes:
            return []
        query = " | ".join("'" + x.replace("\\", "\\\\").replace("'", "''") + "'" for x in lexemes)
        rows = await _rows(
            conn, f"SELECT {_ITEM}, cardinality(ARRAY(SELECT unnest(tsvector_to_array(words))"
                  " INTERSECT SELECT unnest(%(lexemes)s::text[])))::float / %(n)s AS share FROM"
                  f" (SELECT * FROM memory_items WHERE {where} AND words @@ %(query)s::tsquery"
                  " ORDER BY created_at DESC LIMIT 500) AS memory_items ORDER BY share DESC, created_at DESC"
                  " LIMIT %(limit)s", {**params, "lexemes": lexemes, "n": len(lexemes), "query": query})
        return [(_item(row[:-1]), row[-1]) for row in rows]

    async def grant(self, *, grantor: str, grantee: str, agent: str, expires_at: datetime,
                    type: str | None = None, owner_approved: bool = False) -> r.Grant:
        """Let `grantee` read the items of `agent`. Only the coordinator grants. Raises MemoryRefused:
        grant_not_allowed, owner_approval_needed."""
        names, now = load_roles(), self._clock()
        if (grantor != COORDINATOR or grantee not in names or agent not in names or grantee == agent
                or expires_at <= now or (type is not None and type not in r.TYPES)):
            raise r.MemoryRefused("grant_not_allowed")
        if type == r.PROCEDURAL and not owner_approved:
            raise r.MemoryRefused("owner_approval_needed")
        scope_filter = {"agent": agent} | ({"type": type} if type else {})
        async with self._pool.connection() as conn, conn.transaction():
            grant = _grant(await (await conn.execute(
                "INSERT INTO memory_grants (id, tenant, grantor, grantee, scope_filter, owner_approved,"
                f" created_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_GRANT}",
                (str(uuid.uuid4()), tenancy.current_tenant(), grantor, grantee, json.dumps(scope_filter),
                 owner_approved, now, expires_at))).fetchone())
            await self._event(conn, grantor, "grant", [], now, grant_id=grant.id)
        return grant

    # ── the owner's controls (VOX-CTL-005) ───────────────────────────────────

    async def items(self, *, scope: str | None = None, type: str | None = None, trust: str | None = None,
                    state: str | None = None, q: str | None = None, limit: int = 50,
                    before: tuple[datetime, str] | None = None, project_id: str | None = None,
                    kind: str | None = None) -> list[r.Item]:
        """The tenant's items, newest first. Without `state`, everything but earlier versions. `q`
        finds items that hold every word of it. What projects remember is there only when `scope` asks for it."""
        where, params = ["deleted_at IS NULL"], {"limit": limit}
        if scope is None:
            where.append("scope <> 'project'")
        for name, value in (("scope", scope), ("type", type), ("trust", trust), ("state", state),
                            ("project_id", project_id), ("kind", kind)):
            if value is not None:
                where.append(f"{name} = %({name})s")
                params[name] = value
        if state is None:
            where.append("state <> 'superseded'")
        if q:
            where.append("words @@ plainto_tsquery('english', %(q)s)")
            params["q"] = q
        if before is not None:
            where.append("(created_at, id) < (%(before_at)s, %(before_id)s)")
            params |= {"before_at": before[0], "before_id": before[1]}
        async with self._pool.connection() as conn, conn.transaction():
            items = await self._select(conn, " AND ".join(where), params)
            await self._event(conn, r.OWNER, "read", [i.id for i in items], self._clock())
        return items

    async def stated_facts(self, predicate: str) -> list[r.Item]:
        """The person's own facts with this predicate that they stated or confirmed, ordered by subject."""
        async with self._pool.connection() as conn, conn.transaction():
            items = await self._select(
                conn, "deleted_at IS NULL AND state = 'active' AND scope = 'person' AND person IS NULL"
                      " AND type = 'semantic' AND predicate = %(predicate)s AND trust = ANY(%(stated)s)",
                {"predicate": predicate, "stated": [r.OWNER_ASSERTED, r.USER_STATED], "limit": None})
            if items:
                await self._event(conn, r.OWNER, "read", [i.id for i in items], self._clock())
        return sorted(items, key=lambda i: i.subject)

    async def earlier_versions(self, items: Sequence[r.Item]) -> dict[str, list[r.Item]]:
        """For each item id, the superseded versions of it, newest first. For an item that is itself
        superseded, only those before it."""
        roots = list({i.root_id for i in items})
        async with self._pool.connection() as conn:
            chain = await self._select(conn, "deleted_at IS NULL AND root_id = ANY(%(roots)s)",
                                       {"roots": roots, "limit": None})
        return {i.id: [v for v in chain if v.root_id == i.root_id and v.id != i.id and v.state == r.SUPERSEDED
                       and (i.state != r.SUPERSEDED or v.created_at <= i.created_at)] for i in items}

    async def contradicted(self, items: Sequence[r.Item]) -> dict[str, r.Item]:
        """For each item in conflict, the active fact it contradicts, by the item's id. An item is not
        there when that fact has gone meanwhile."""
        async with self._pool.connection() as conn:
            found = {i.id: await self._rivals(conn, _place(i), i.subject, i.predicate, but=i.id, content=_value_of(i))
                     for i in items if i.state == r.CONFLICT}
        return {item_id: rivals[0] for item_id, rivals in found.items() if rivals}

    async def correct(self, item_id: str, content: str) -> r.Item | None:
        """The owner's words replace an item: a new version, marked theirs. The old one is kept as
        superseded. None when there is no such item; MemoryRefused(superseded) for an old version."""
        if not content.strip() or len(content) > r.MAX_CONTENT_CHARS:
            raise r.MemoryRefused("content_length")
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            old = await self._by_id(conn, item_id)
            if old is None:
                return None
            if old.state == r.SUPERSEDED:
                raise r.MemoryRefused("superseded")
            place = _place(old)
            others = await self._rivals(conn, place, old.subject, old.predicate, but=old.id, content=_value_of(old, content))
            item = await self._insert(conn, {**place, "subject": old.subject, "predicate": old.predicate},
                                      content=content, trust=r.OWNER_ASSERTED, source_kind=r.OWNER,
                                      source_ref=None, written_by=None, state=r.ACTIVE, kind=old.kind,
                                      replaces=[old, *others], now=now)
            await self._event(conn, r.OWNER, "correct", [item.id, old.id], now, content=item,
                              source_kind=r.OWNER)
        self._changed(item.id)
        return item

    async def confirm(self, item_id: str) -> r.Item | None:
        """The owner vouches for an item: it is active, theirs, and wins over a fact it contradicts.
        Where it came from stays on it. None when there is no such item; MemoryRefused(superseded)
        for an old version."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            item = await self._by_id(conn, item_id)
            if item is None:
                return None
            if item.state == r.SUPERSEDED:
                raise r.MemoryRefused("superseded")
            rivals = await self._rivals(conn, _place(item), item.subject, item.predicate, but=item.id, content=_value_of(item))
            if rivals:
                await self._supersede(conn, rivals, now)
                await conn.execute(
                    "UPDATE memory_items SET root_id = %s, supersedes_id = COALESCE(supersedes_id, %s)"
                    " WHERE root_id = %s", (rivals[0].root_id, rivals[0].id, item.root_id))
            item = _item(await (await conn.execute(
                "UPDATE memory_items SET state = 'active', trust = %s, confirmed_at = %s"
                f" WHERE id = %s RETURNING {_ITEM}", (r.OWNER_ASSERTED, now, item.id))).fetchone())
            await self._event(conn, r.OWNER, "confirm", [item.id], now, content=item,
                              source_kind=item.source_kind)
        self._changed(item.id)
        return item

    async def delete(self, item_id: str, *, history: bool = False) -> bool:
        """Forget an item and every version of it. The words, the embedding, the subject and the
        source are gone when this returns; a row with no content stays as the tombstone. The turns that held it are not read again
        (forgetting.py), and with `history` their words are gone too. The conversations that are open are clean when this returns."""
        return await self._forget(lambda conn: self._by_id(conn, item_id), history=history) is not None

    async def delete_matching(self, words: str, project_id: str | None = None, *, history: bool = False) -> str | None:
        """Forget the one item of the person or the tenant, or of this project, that holds all these words. None,
        and nothing changes, when no item does or more than one, unless one of them is exactly these words."""
        async def one(conn) -> r.Item | None:
            found = await self._matching(conn, words, project_id)
            exactly = [i for i in found if r.same_words(i.content, words)]
            return found[0] if len(found) == 1 else exactly[0] if len(exactly) == 1 else None
        return await self._forget(one, history=history)

    async def delete_said(self, words: str, *, history: bool = False) -> str | None:
        """Forget what was only said, in a conversation, and never kept: it is not read again. None when an item holds the words, which
        is then for the person to choose, or when nothing that is still read does."""
        return await self._forget(None, words=words, history=history)

    async def redact_last(self) -> int:
        """What the last forgetting left in the chat history is removed there too. How many entries."""
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            return await forgetting.redact_last(conn)

    async def _matching(self, conn, words: str, project_id: str | None) -> list[r.Item]:
        return await self._select(
            conn, "deleted_at IS NULL AND state <> 'superseded' AND"
                  f" {_OF_PERSON if project_id is None else OF_PROJECT}"
                  " AND words @@ plainto_tsquery('english', %(words)s)", {"words": words, "project": project_id, "limit": 5})

    async def _forget(self, find: Callable[[Any], Awaitable[r.Item | None]] | None, *, words: str = "", history: bool = False) -> str | None:
        """The one way in which something is forgotten. It goes on to its end when whoever asked stops waiting: what is gone from the
        database is then gone from the conversations too."""
        return await self._to_its_end(self._forgetting(find, words, history))

    async def _to_its_end(self, work) -> Any:
        task = asyncio.create_task(work, name="memory-forget")
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
        return await asyncio.shield(task)

    async def _forgetting(self, find, words: str, history: bool) -> str | None:
        now, items = self._clock(), []
        with epoch.forgetting():            # until this is over, nobody begins an answer
            async with self._pool.connection() as conn, conn.transaction():
                await self._lock(conn)
                if find is None:
                    purge = None if await self._matching(conn, words, None) else await forgetting.words_only(conn, words, history=history)
                elif (item := await find(conn)) is not None:
                    items = await self._with_it(conn, item)
                    held = await self._select(conn, "deleted_at IS NULL AND root_id = ANY(%(roots)s::uuid[])", {"roots": [i.root_id for i in items], "limit": None})
                    for each in items:
                        await self._delete(conn, each, now)
                    seen = {turn: given for hook in SEEN for turn, given in hook().items()}
                    purge = await forgetting.within(conn, [i.id for i in held], [i.content for i in held], seen, project=item.project_id, history=history)
                else:
                    purge = None
            if purge is None:
                return None
            await self._tell_open(purge, items)
        for each in items:
            self._changed(each.id)
        return items[0].id if items else purge.log_id

    async def _tell_open(self, purge: forgetting.Purge, items: Sequence[r.Item] = ()) -> None:
        epoch.is_now(purge.epoch)
        for each in items:
            _tell(FORGOTTEN, each)
        for hook in list(PURGE):
            try:
                await hook(purge)
            except Exception as exc:  # noqa: BLE001 - every open conversation compares the epoch before it answers, and starts clean when it was not cleaned
                log.error("memory: the open conversations were not cleaned error=%s", type(exc).__name__)

    async def _with_it(self, conn, item: r.Item) -> list[r.Item]:
        """The item, the ones that say the same in the same place, and what was drawn from it or what it was drawn from."""
        found = {item.root_id: item}
        for other in await self._select(conn, f"{_SAME_PLACE} AND state <> 'superseded'", {**_place(item), "limit": 2000}):
            if other.root_id not in found and r.same_words(other.content, item.content) and r.has_not(other.content) == r.has_not(item.content):
                found[other.root_id] = other
        ids = [i.id for i in found.values()]
        for other in await self._select(conn, "deleted_at IS NULL AND (cites && %(ids)s::uuid[] OR id = ANY(ARRAY(SELECT unnest(cites) FROM memory_items WHERE id = ANY(%(ids)s::uuid[]))))",
                                        {"ids": ids, "limit": None}):
            found.setdefault(other.root_id, other)
        return list(found.values())

    async def epoch(self) -> int:
        """How often something was forgotten, as the database has it: for work that commits later, under `only_if`."""
        async with self._pool.connection() as conn:
            return await self._epoch(conn)

    async def _epoch(self, conn) -> int:
        rows = await _rows(conn, "SELECT epoch FROM memory_state")
        return rows[0][0] if rows else 0

    async def _still(self, conn, only_if: int | None) -> None:
        """In a transaction that holds the lock: raises when something was forgotten since `only_if` was read."""
        if only_if is not None and await self._epoch(conn) != only_if:
            raise epoch.Outdated

    async def grants(self) -> list[r.Grant]:
        """Every grant ever made, newest first."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                f"SELECT {_GRANT} FROM memory_grants ORDER BY created_at DESC, id DESC")).fetchall()
        return [_grant(row) for row in rows]

    async def revoke(self, grant_id: str) -> bool:
        """End a grant: the grantee's next read is without it. False when there is none."""
        if (key := _uuid(grant_id)) is None:
            return False
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            row = await (await conn.execute(
                "SELECT revoked_at FROM memory_grants WHERE id = %s FOR UPDATE", (key,))).fetchone()
            if row is None:
                return False
            if row[0] is None:
                await conn.execute("UPDATE memory_grants SET revoked_at = %s WHERE id = %s", (now, key))
                await self._event(conn, r.OWNER, "revoke", [], now, grant_id=key)
        return True

    async def export(self, person: str | None = None) -> dict[str, list[dict[str, Any]]]:
        """The tenant's items (every version), grants, memory events and which answers used an item, as plain rows;
        with `person`, that person's items and the rows that name them."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            where, params = "deleted_at IS NULL", {"limit": None}
            if person is not None:
                where, params = where + " AND person = %(person)s", {**params, "person": person}
            items = await self._select(conn, where, params)
            ids = [i.id for i in items]
            await self._event(conn, r.OWNER, "export", ids, now)
            names = ("id", "actor", "operation", "item_ids", "grant_id", "content_hash", "source_kind", "at")
            rows = await (await conn.execute(
                f"SELECT {', '.join(names)} FROM memory_events WHERE %s OR item_ids && %s::uuid[] ORDER BY seq",
                (person is None, ids))).fetchall()
            used = ("session_id", "turn_id", "run_id", "agent", "rule", "found", "item_ids", "kept_ids", "at")
            uses = await _rows(conn, f"SELECT {', '.join(used)} FROM memory_uses WHERE %s OR item_ids && %s::uuid[] OR kept_ids && %s::uuid[] ORDER BY at, id",
                               (person is None, ids, ids))
            grants = [] if person is not None else await (await conn.execute(
                f"SELECT {_GRANT} FROM memory_grants ORDER BY created_at, id")).fetchall()
        return {"items": [{f.name: getattr(i, f.name) for f in fields(i)} for i in items],
                "grants": [{f.name: getattr(g, f.name) for f in fields(g)} for g in map(_grant, grants)],
                "uses": [dict(zip(used, row, strict=True)) for row in uses],
                "events": [dict(zip(names, row, strict=True)) for row in rows]}

    # ── what runs behind (service.py, upkeep.py) ─────────────────────────────

    async def unembedded(self, model: str, limit: int) -> list[r.Item]:
        """Items whose words have no embedding of this model yet, newest first."""
        async with self._pool.connection() as conn:
            return await self._select(
                conn, f"deleted_at IS NULL AND state <> 'superseded' AND {_NOT_EMBEDDED}",
                {"model": model, "limit": limit})

    async def set_embedding(self, item: r.Item, vector: Sequence[float], model: str) -> None:
        """Keep an item's embedding, unless it changed or went meanwhile, and fold it together with a
        near duplicate on the same subject: one becomes an earlier version of the other. The later one
        stands, unless the earlier is more trusted. Episodes are never folded: each happened."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            row = await (await conn.execute(
                "UPDATE memory_items SET embedding = %s::vector, embedding_model = %s WHERE id = %s"
                f" AND content_hash = %s AND deleted_at IS NULL RETURNING {_ITEM}",
                (_vector(vector), model, item.id, item.content_hash))).fetchone()
            if row is None or (item := _item(row)).state != r.ACTIVE or item.type == r.EPISODIC:
                return
            near = await _rows(
                conn, f"SELECT {_ITEM} FROM memory_items WHERE {_SAME_PLACE} AND state = 'active' AND id <> %(id)s"
                      # One that writes for a project names a subject differently each time.
                      " AND (scope = 'project' OR subject IS NOT DISTINCT FROM %(subject)s) AND embedding_model = %(model)s"
                      " AND 1 - (embedding <=> %(vector)s::vector) >= %(near)s"
                      " ORDER BY embedding <=> %(vector)s::vector LIMIT 5",
                {**_place(item), "id": item.id, "subject": item.subject, "model": model,
                 "vector": _vector(vector), "near": r.NEAR_DUPLICATE})
            twin = next((t for t in map(_item, near) if r.same_telling_words(t.content, item.content)), None)
            if twin is None:
                return
            old, new = sorted((twin, item), key=lambda i: (i.created_at, i.id))
            keep, drop = (old, new) if r.outranks(old.trust, new.trust) else (new, old)
            await self._supersede(conn, [drop], now)
            await conn.execute("UPDATE memory_items SET root_id = %s WHERE root_id = %s", (drop.root_id, keep.root_id))
            await conn.execute("UPDATE memory_items SET supersedes_id = COALESCE(supersedes_id, %s) WHERE id = %s",
                               (drop.id, keep.id))
            await self._event(conn, r.ENGINE, "write", [keep.id, drop.id], now)
        self._changed(keep.id)

    async def expire(self) -> int:
        """Empty what has passed its time: an untrusted item nobody confirmed, a conversation's items
        after it ended, a proposal without an answer, and an episode that no fact cites. Old receipts go too."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            ids = await self._empty(
                conn, "deleted_at IS NULL AND ("
                      " (trust = 'external_untrusted' AND created_at < %(untrusted)s)"
                      f" OR ({r.PROPOSED} AND created_at < %(proposal)s)"
                      " OR (scope = 'session' AND COALESCE((SELECT m.ended_at FROM meetings m"
                      "     WHERE m.id = memory_items.session_id), created_at) < %(session)s)"
                      " OR (type = 'episodic' AND created_at < %(episode)s AND id NOT IN (SELECT unnest(f.cites)"
                      "     FROM memory_items f WHERE f.type = 'semantic' AND f.deleted_at IS NULL)))",
                {"untrusted": now - timedelta(days=r.UNTRUSTED_DAYS),
                 "proposal": now - timedelta(days=r.PROPOSAL_DAYS),
                 "session": now - timedelta(days=r.SESSION_DAYS),
                 "episode": now - timedelta(days=r.EPISODE_DAYS)}, now)
            await conn.execute("DELETE FROM memory_uses WHERE at < %s", (now - timedelta(days=r.USE_DAYS),))
            await conn.execute("DELETE FROM memory_lineage WHERE relation = 'used_in' AND at < %s", (now - timedelta(days=r.USE_DAYS),))
        for item_id in ids:
            self._changed(item_id)
        return len(ids)

    async def unread_episodes(self, limit: int) -> list[r.Item]:
        """Trusted episodes that no consolidation has read yet, the oldest first, all of one place.
        What came from outside is left out: nothing is drawn from it."""
        async with self._pool.connection() as conn:
            where = ("deleted_at IS NULL AND state = 'active' AND type = 'episodic' AND consolidated_at IS NULL"
                     " AND trust <> 'external_untrusted'")
            rows = await _rows(conn, f"SELECT {_ITEM} FROM memory_items WHERE {where} ORDER BY created_at, id LIMIT 1")
            if not rows:
                return []
            rows = await _rows(conn, f"SELECT {_ITEM} FROM memory_items WHERE {where} AND {_SAME_PLACE}"
                                     " ORDER BY created_at, id LIMIT %(limit)s",
                               {**_place(_item(rows[0])), "limit": limit})
        return [_item(row) for row in rows]

    async def store_drawn_facts(self, episodes: Sequence[r.Item],
                                facts: Sequence[tuple[r.NewItem, bool, Sequence[str]]], only_if: int | None = None) -> None:
        """Keep what was drawn from these episodes and mark them read, together. A fact is (item,
        whether the scan flagged it, the episodes it cites). It is on probation, quarantined, until
        later episodes give the same fact twice more or the owner confirms it. One the scan flagged
        waits for the owner alone."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            await self._still(conn, only_if)
            drawn = [await self._draw(conn, new, flagged, list(cites), now) for new, flagged, cites in facts]
            await conn.execute("UPDATE memory_items SET consolidated_at = %s WHERE id = ANY(%s)",
                               (now, [e.id for e in episodes]))
        for item_id in drawn:
            self._changed(item_id)

    async def _draw(self, conn, new: r.NewItem, flagged: bool, cites: list[str], now: datetime) -> str:
        place = {k: getattr(new, k) for k in _PLACE}
        same = await self._first(
            conn, f"{_SAME_PLACE} AND content_hash = %(hash)s AND state <> 'superseded'"
                  " AND subject = %(subject)s AND predicate = %(predicate)s",
            {**place, "hash": r.content_hash(new.content), "subject": new.subject, "predicate": new.predicate})
        if same is None:
            same = await self._insert(conn, {**place, "subject": new.subject, "predicate": new.predicate},
                                      content=new.content, trust=new.trust, source_kind=new.source_kind,
                                      source_ref=None, written_by=None, state=r.QUARANTINED, replaces=[], now=now)
            await conn.execute("UPDATE memory_items SET cites = %s::uuid[] WHERE id = %s", (cites, same.id))
        else:
            ((times,),) = await _rows(
                conn, "UPDATE memory_items SET confirmations = confirmations + 1,"
                      " cites = ARRAY(SELECT DISTINCT unnest(cites || %s::uuid[])) WHERE id = %s"
                      " RETURNING confirmations", (cites, same.id))
            if (same.state == r.QUARANTINED and same.source_kind == r.SOURCE_CONSOLIDATION and not flagged
                    and times >= r.CONFIRMATIONS_NEEDED):
                rivals = await self._rivals(conn, place, new.subject, new.predicate)
                state = r.CONFLICT if rivals else r.ACTIVE      # it outranks no other fact
                await conn.execute("UPDATE memory_items SET state = %s WHERE id = %s", (state, same.id))
        await self._event(conn, r.ENGINE, "write", [same.id], now, content=same, source_kind=new.source_kind)
        return same.id

    def _changed(self, item_id: str) -> None:
        self._publish("memory.changed", {"itemId": item_id})
        _tell(CHANGED, item_id)

    # ── inside a transaction ─────────────────────────────────────────────────

    async def _lock(self, conn) -> None:
        """One writer at a time in this tenant, so two facts about one thing are never both active."""
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '.memory', 0))")

    async def _empty(self, conn, where: str, params: dict, now: datetime) -> list[str]:
        """The engine empties these rows. What nobody decided about leaves no trace of a decision."""
        rows = await _rows(conn, f"UPDATE memory_items SET {_EMPTIED}, deleted_at = %(now)s WHERE {where} RETURNING id", {**params, "now": now})
        ids = [str(row[0]) for row in rows]
        if ids:
            await self._event(conn, r.ENGINE, "expire", ids, now)
        return ids

    async def _delete(self, conn, item: r.Item, now: datetime) -> None:
        """Empty an item and every version of it. The owner asked. Of a proposal that is a no, and its digest is kept."""
        if r.is_proposal(item):
            await conn.execute("INSERT INTO memory_declined (digest, at) VALUES (%s, %s) ON CONFLICT DO NOTHING", (r.digest_of(item.content), now))
        rows = await _rows(conn, f"UPDATE memory_items SET {_EMPTIED}, deleted_at = %s WHERE root_id = %s"
                                 " AND deleted_at IS NULL RETURNING id", (now, item.root_id))
        await self._event(conn, r.OWNER, "delete", [str(row[0]) for row in rows], now, source_kind=item.source_kind)
        log.info("memory: deleted item=%s versions=%d", item.id, len(rows))

    async def _select(self, conn, where: str, params: dict) -> list[r.Item]:
        rows = await (await conn.execute(
            f"SELECT {_ITEM} FROM memory_items WHERE {where} ORDER BY created_at DESC, id DESC LIMIT %(limit)s",
            params)).fetchall()
        return [_item(row) for row in rows]

    async def _first(self, conn, where: str, params: dict) -> r.Item | None:
        found = await self._select(conn, where, {**params, "limit": 1})
        return found[0] if found else None

    async def _by_id(self, conn, item_id: str) -> r.Item | None:
        if (key := _uuid(item_id)) is None:
            return None
        return await self._first(conn, "deleted_at IS NULL AND id = %(id)s", {"id": key})

    async def _rivals(self, conn, place: dict, subject: str | None, predicate: str | None, *,
                      but: str | None = None, content: str | None = None) -> list[r.Item]:
        """The active facts about the same thing in the same place, and those that give another value of what `content` says."""
        if place["type"] != r.SEMANTIC:
            return []
        found = [i for i in await self._select(
            conn, f"{_SAME_PLACE} AND state = 'active' AND subject = %(subject)s AND predicate = %(predicate)s",
            {**place, "subject": subject, "predicate": predicate, "limit": None}) if i.id != but]
        if content is not None:
            ((words,),) = await _rows(conn, "SELECT tsvector_to_array(to_tsvector('english', %s))", (content,))
            near = await self._by_words(conn, f"{_SAME_PLACE} AND state = 'active' AND kind IS DISTINCT FROM 'question'", {**place, "limit": 50}, words)
            other = r.other_value if place["scope"] == r.PROJECT else lambda old, new: r.replaces(new, old)
            found += [i for i, _ in near if i.id != but and i.id not in {f.id for f in found} and other(i.content, content)]
        return found

    async def _supersede(self, conn, items: Sequence[r.Item], now: datetime) -> None:
        await conn.execute("UPDATE memory_items SET state = 'superseded', valid_to = %s WHERE id = ANY(%s)",
                           (now, [i.id for i in items]))

    async def _insert(self, conn, place: dict, *, content: str, replaces: Sequence[r.Item], now: datetime,
                      **values) -> r.Item:
        item_id = str(uuid.uuid4())
        first = replaces[0] if replaces else None
        if replaces:
            await self._supersede(conn, replaces, now)
            await conn.execute("UPDATE memory_items SET root_id = %s WHERE root_id = ANY(%s)",
                               (first.root_id, [i.root_id for i in replaces]))
        row = {**place, **values, "id": item_id, "tenant": tenancy.current_tenant(), "content": content,
               "content_hash": r.content_hash(content), "root_id": first.root_id if first else item_id,
               "supersedes_id": first.id if first else None, "created_at": now, "valid_from": now}
        return _item(await (await conn.execute(
            f"INSERT INTO memory_items ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})"
            f" RETURNING {_ITEM}", tuple(row.values()))).fetchone())

    async def _event(self, conn, actor: str, operation: str, item_ids: list[str], now: datetime, *,
                     content: r.Item | None = None, source_kind: str | None = None,
                     grant_id: str | None = None) -> str:
        event_id = str(uuid.uuid4())
        digest = input_digest(content.id, content.content) if content is not None else None
        await conn.execute(
            "INSERT INTO memory_events (id, tenant, actor, operation, item_ids, grant_id, content_hash,"
            " source_kind, at, turn_id) VALUES (%s, %s, %s, %s, %s::uuid[], %s, %s, %s, %s, %s)",
            (event_id, tenancy.current_tenant(), actor, operation, item_ids, grant_id, digest,
             source_kind, now, cause.turn_of()))
        return event_id


def _place(item: r.Item) -> dict:
    return {k: getattr(item, k) for k in _PLACE}


def _value_of(item: r.Item | r.NewItem, content: str | None = None) -> str | None:
    """The words to look for another value of, for _rivals: those of an item of a project that states something, and a sentence of the
    person's on what a thing of theirs is."""
    said = content or item.content
    if item.scope == r.PROJECT:
        return said if item.kind != r.QUESTION else None
    return said if item.scope == r.PERSON and r.says_what_it_is(said) else None
