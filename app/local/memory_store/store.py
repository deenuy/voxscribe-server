"""The one place that reads and writes shared memory (migration 032, ADR 0006).

It enforces the rules whoever calls: the tenant boundary (the pool selects the tenant's schema), the
scopes and grants, the trust level taken from the kind of source, what waits for the owner, and what
may supersede what. Each method is one transaction that also writes its memory event, so nothing is
read or changed without one. An event and a log line hold identifiers, codes and digests, never a
remembered word.

Left to PL86, which builds on this module: the scan for injection patterns, secrets and personal data
(its answer is write()'s required `flagged`), embeddings (the column is there and stays NULL), the
ranking and the caps on what a model is given (visible() applies scope, grants and state only),
writes that happen by themselves, consolidation and expiry.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import fields
from datetime import UTC, datetime
from typing import Any

from app.local import tenancy
from app.local.agents.roles import COORDINATOR, load_roles
from app.local.gate_records import input_digest
from app.local.memory_store import records as r

log = logging.getLogger("app.local.memory")

_COLUMNS = tuple(f.name for f in fields(r.Item))
_ITEM = ", ".join(_COLUMNS)
_GRANT = ", ".join(f.name for f in fields(r.Grant))
_IDS = ("id", "root_id", "supersedes_id")

MAX_VISIBLE = 20            # ADR 0006, read path: the most a search takes into ranking

# What a role may read: the tenant's, its person's and its session's items, its own, and another
# role's when a grant in force covers them. A routine needs a grant the owner approved.
_READABLE = """
    deleted_at IS NULL AND state = 'active' AND (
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

# Rows two items must share to be about the same thing.
_SAME_PLACE = ("deleted_at IS NULL AND scope = %(scope)s AND person IS NOT DISTINCT FROM %(person)s"
               " AND agent IS NOT DISTINCT FROM %(agent)s AND session_id IS NOT DISTINCT FROM %(session_id)s"
               " AND type = %(type)s")


def _now() -> datetime:
    return datetime.now(UTC)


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
    def __init__(self, pool, *, clock: Callable[[], datetime] = _now) -> None:
        self._pool = pool
        self._clock = clock

    @classmethod
    def for_app(cls, app) -> MemoryStore:
        return cls(app.state.store.pool, clock=getattr(app.state, "clock", None) or _now)

    # ── what agents do ───────────────────────────────────────────────────────

    async def write(self, new: r.NewItem, *, flagged: bool) -> r.Item:
        """Remember something. `flagged` is the scan's answer: True keeps the item from every role
        until the owner decides. Words already remembered in the same place are not stored twice. A
        fact that contradicts an active one supersedes it or is kept as a conflict (may_supersede)."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            place = {k: getattr(new, k) for k in ("scope", "person", "agent", "session_id", "type")}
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
                                                but=same.id if same is not None else None)
                    if all(r.may_supersede(new.trust, other.trust) for other in others):
                        replaced += others
                    else:
                        state, replaced = r.CONFLICT, []
                item = await self._insert(conn, {**place, "subject": new.subject, "predicate": new.predicate},
                                          content=new.content, trust=new.trust, source_kind=new.source_kind,
                                          source_ref=new.source_ref, written_by=new.written_by, state=state,
                                          replaces=replaced, now=now)
            actor = new.written_by or (r.OWNER if new.source_kind == r.OWNER else r.ENGINE)
            await self._event(conn, actor, "write", [item.id], now, content=item,
                              source_kind=new.source_kind)
        log.info("memory: write item=%s scope=%s type=%s trust=%s state=%s", item.id, item.scope, item.type,
                 item.trust, item.state)
        return item

    async def visible(self, reader: r.Reader, *, types: Sequence[str] = r.TYPES,
                      limit: int = MAX_VISIBLE) -> list[r.Item]:
        """The active items this role may read now, newest first, with one read event."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            items = await self._select(
                conn, f"{_READABLE} AND type = ANY(%(types)s)",
                {"agent": reader.agent, "person": reader.person, "session_id": reader.session_id, "now": now,
                 "types": list(types), "limit": min(limit, MAX_VISIBLE)})
            await self._event(conn, reader.agent, "read", [i.id for i in items], now)
        return items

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
                    before: tuple[datetime, str] | None = None) -> list[r.Item]:
        """The tenant's items, newest first. Without `state`, everything but earlier versions. `q`
        finds items that hold every word of it."""
        where, params = ["deleted_at IS NULL"], {"limit": limit}
        for name, value in (("scope", scope), ("type", type), ("trust", trust), ("state", state)):
            if value is not None:
                where.append(f"{name} = %({name})s")
                params[name] = value
        if state is None:
            where.append("state <> 'superseded'")
        if q:
            where.append("to_tsvector('english', content) @@ plainto_tsquery('english', %(q)s)")
            params["q"] = q
        if before is not None:
            where.append("(created_at, id) < (%(before_at)s, %(before_id)s)")
            params |= {"before_at": before[0], "before_id": before[1]}
        async with self._pool.connection() as conn, conn.transaction():
            items = await self._select(conn, " AND ".join(where), params)
            await self._event(conn, r.OWNER, "read", [i.id for i in items], self._clock())
        return items

    async def earlier_versions(self, items: Sequence[r.Item]) -> dict[str, list[r.Item]]:
        """For each item id, the superseded versions of it, newest first. For an item that is itself
        superseded, only those before it."""
        roots = list({i.root_id for i in items})
        async with self._pool.connection() as conn:
            chain = await self._select(conn, "deleted_at IS NULL AND root_id = ANY(%(roots)s)",
                                       {"roots": roots, "limit": None})
        return {i.id: [v for v in chain if v.root_id == i.root_id and v.id != i.id and v.state == r.SUPERSEDED
                       and (i.state != r.SUPERSEDED or v.created_at <= i.created_at)] for i in items}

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
            others = await self._rivals(conn, place, old.subject, old.predicate, but=old.id)
            item = await self._insert(conn, {**place, "subject": old.subject, "predicate": old.predicate},
                                      content=content, trust=r.OWNER_ASSERTED, source_kind=r.OWNER,
                                      source_ref=None, written_by=None, state=r.ACTIVE,
                                      replaces=[old, *others], now=now)
            await self._event(conn, r.OWNER, "correct", [item.id, old.id], now, content=item,
                              source_kind=r.OWNER)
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
            rivals = await self._rivals(conn, _place(item), item.subject, item.predicate, but=item.id)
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
        return item

    async def delete(self, item_id: str) -> bool:
        """Forget an item and every version of it. The words, the embedding, the subject and the
        source are gone when this returns; a row with no content stays as the tombstone."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            item = await self._by_id(conn, item_id)
            if item is None:
                return False
            rows = await (await conn.execute(
                "UPDATE memory_items SET content = NULL, content_hash = NULL, embedding = NULL, subject = NULL,"
                " predicate = NULL, source_ref = NULL, cites = '{}', deleted_at = %s WHERE root_id = %s RETURNING id",
                (now, item.root_id))).fetchall()
            ids = [str(row[0]) for row in rows]
            await self._event(conn, r.OWNER, "delete", ids, now, source_kind=item.source_kind)
        log.info("memory: deleted item=%s versions=%d", item_id, len(ids))
        return True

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
        """The tenant's items (every version), grants and memory events as plain rows; with `person`,
        that person's items and the events that name them."""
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
            grants = [] if person is not None else await (await conn.execute(
                f"SELECT {_GRANT} FROM memory_grants ORDER BY created_at, id")).fetchall()
        return {"items": [{f.name: getattr(i, f.name) for f in fields(i)} for i in items],
                "grants": [{f.name: getattr(g, f.name) for f in fields(g)} for g in map(_grant, grants)],
                "events": [dict(zip(names, row, strict=True)) for row in rows]}

    # ── inside a transaction ─────────────────────────────────────────────────

    async def _lock(self, conn) -> None:
        """One writer at a time in this tenant, so two facts about one thing are never both active."""
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '.memory', 0))")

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
                      but: str | None = None) -> list[r.Item]:
        """The active facts about the same thing in the same place."""
        if place["type"] != r.SEMANTIC:
            return []
        return [i for i in await self._select(
            conn, f"{_SAME_PLACE} AND state = 'active' AND subject = %(subject)s AND predicate = %(predicate)s",
            {**place, "subject": subject, "predicate": predicate, "limit": None}) if i.id != but]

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
                     grant_id: str | None = None) -> None:
        digest = input_digest(content.id, content.content) if content is not None else None
        await conn.execute(
            "INSERT INTO memory_events (id, tenant, actor, operation, item_ids, grant_id, content_hash,"
            " source_kind, at) VALUES (%s, %s, %s, %s, %s::uuid[], %s, %s, %s, %s)",
            (str(uuid.uuid4()), tenancy.current_tenant(), actor, operation, item_ids, grant_id, digest,
             source_kind, now))


def _place(item: r.Item) -> dict:
    return {k: getattr(item, k) for k in ("scope", "person", "agent", "session_id", "type")}
