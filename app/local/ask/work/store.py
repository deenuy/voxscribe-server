"""The rows of works and pages (migration 049), in the tenant's scope. No word of theirs goes to a log or an event."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.timefmt import iso_z

WAITING, RUNNING, ASKING, DONE, FAILED, STOPPED = "waiting", "running", "asking", "done", "failed", "stopped"
OPEN = (WAITING, RUNNING)
SHOWN = 20


@dataclass
class Work:
    id: str
    thread_id: str
    kind: str
    title: str
    request: str
    about: str = ""
    begun_by: str | None = None
    source: dict = field(default_factory=dict)      # {page, pick}: what it goes on from
    state: str = WAITING
    doing: str = ""
    steps: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    answer: dict | None = None                      # of a person, for a work that waited for it
    reason: str | None = None
    tries: int = 0
    created_at: object = None
    started_at: object = None
    ended_at: object = None


_WORK = "id::text, thread_id::text, kind, title, request, about, begun_by::text, source, state, doing, steps, notes, answer, reason, tries, created_at, started_at, ended_at"
_CARD = "id::text, kind, title, summary, pinned, thread_id::text, work_id::text, created_at, coalesce(jsonb_path_query_array(blocks, '$[*] ? (@.type == \"section\").title'), '[]') AS contents"


def _plain(value):
    """PostgreSQL holds no NUL, in a text or in JSON."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list) else value


class Store:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Store:
        return cls(app.state.store.pool)

    async def _all(self, sql: str, params: Sequence | dict = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else [{}] * max(0, done.rowcount)
            await conn.commit()
        return rows

    # ── works ────────────────────────────────────────────────────────────────

    async def add(self, w: Work) -> None:
        await self._all("INSERT INTO works (id, tenant, thread_id, begun_by, kind, title, request, about, source, doing, steps) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (w.id, tenancy.current_tenant(), w.thread_id, w.begun_by, w.kind, _plain(w.title), _plain(w.request), _plain(w.about), Jsonb(_plain(w.source)), w.doing, Jsonb(w.steps)))

    async def get(self, work: str) -> Work | None:
        rows = await self._all(f"SELECT {_WORK} FROM works WHERE id = %s", (work,))
        return Work(**rows[0]) if rows else None

    async def of(self, thread: str | None) -> list[Work]:
        where = "WHERE thread_id = %(t)s" if thread else ""
        rows = await self._all(f"SELECT {_WORK} FROM works {where} ORDER BY created_at DESC LIMIT {SHOWN}", {"t": thread})
        return [Work(**r) for r in rows]

    async def open(self) -> list[Work]:
        """What was not finished, the oldest first."""
        return [Work(**r) for r in await self._all(f"SELECT {_WORK} FROM works WHERE state = ANY(%s) ORDER BY created_at", (list(OPEN),))]

    async def begin(self, work: str) -> bool:
        """False: it was stopped or deleted while it waited."""
        return bool(await self._all("UPDATE works SET state = 'running', started_at = coalesce(started_at, now()), tries = tries + 1, reason = NULL, ended_at = NULL"
                                    " WHERE id = %s AND state = ANY(%s) RETURNING id", (work, list(OPEN))))

    async def later(self, w: Work) -> None:
        """Back among those that wait, without a try being counted: nothing went wrong."""
        w.state = WAITING
        await self._all("UPDATE works SET state = 'waiting', tries = greatest(tries - 1, 0) WHERE id = %s AND state = 'running'", (w.id,))

    async def show(self, w: Work) -> None:
        await self._all("UPDATE works SET doing = %s, steps = %s, notes = %s, title = %s WHERE id = %s", (_plain(w.doing), Jsonb(_plain(w.steps)), _plain(w.notes), _plain(w.title), w.id))

    async def answered(self, work: str, answer: dict, kind: str, title: str, run: str, steps: list[dict]) -> bool:
        """It goes on with the choice of the person, as an answer to the request that brought it. False: it waits for none."""
        return bool(await self._all("UPDATE works SET state = 'waiting', answer = %s, kind = %s, title = %s, begun_by = %s, steps = %s, notes = '{}', doing = '', reason = NULL, ended_at = NULL, started_at = NULL, tries = 0"
                                    " WHERE id = %s AND state = 'asking' RETURNING id", (Jsonb(_plain(answer)), kind, title, run, Jsonb(steps), work)))

    async def asks_in(self, thread: str) -> Work | None:
        """The work of this conversation that waits for a person."""
        rows = await self._all(f"SELECT {_WORK} FROM works WHERE thread_id = %s AND state = 'asking' ORDER BY created_at DESC LIMIT 1", (thread,))
        return Work(**rows[0]) if rows else None

    async def end(self, w: Work, state: str, reason: str | None = None) -> bool:
        w.state, w.reason = state, reason
        return bool(await self._all("UPDATE works SET state = %s, reason = %s, ended_at = now(), doing = '', steps = %s, answer = CASE WHEN %s IN ('done', 'asking') THEN NULL ELSE answer END"
                                    " WHERE id = %s AND state = ANY(%s) RETURNING id", (state, reason, Jsonb(_plain(w.steps)), state, w.id, list(OPEN))))

    async def again(self, work: str) -> bool:
        return bool(await self._all("UPDATE works SET state = 'waiting', reason = NULL, ended_at = NULL, tries = 0 WHERE id = %s AND state IN ('failed', 'stopped') RETURNING id", (work,)))

    async def let_go(self, after) -> None:
        """What has waited for a choice for so long is done, and what was kept to go on is deleted."""
        for r in await self._all("UPDATE works SET state = 'done' WHERE state = 'asking' AND ended_at < now() - %s"
                                 " AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.id = 'work:' || works.id AND a.closed_at IS NULL AND a.expires_at > now()) RETURNING id::text", (after,)):       # unless the person gave it longer (staff/handed.py)
            await self._no_steps(r["id"])

    async def leave(self, work: str) -> bool:
        """The person wants no choice made: it is done with the pages it has. False: it waits for none."""
        if not await self._all("UPDATE works SET state = 'done' WHERE id = %s AND state = 'asking' RETURNING id", (work,)):
            return False
        await self._no_steps(work)
        return True

    async def _no_steps(self, work: str) -> None:
        await self._all("DELETE FROM work_writes WHERE work_id = %s", (work,))
        await self._all("DELETE FROM work_checkpoints WHERE work_id = %s", (work,))

    async def lately(self, since) -> list[tuple[Work, str | None]]:
        """What is open or waits for a choice, and what ended after `since`, each with the agent it belongs to. The newest first."""
        rows = await self._all(f"SELECT {_WORK}, (SELECT r.agent_id::text FROM ask_runs r WHERE r.id = works.begun_by) AS agent FROM works"
                               " WHERE state IN ('waiting', 'running', 'asking') OR ended_at > %s ORDER BY created_at DESC", (since,))
        return [(Work(**{k: v for k, v in r.items() if k != "agent"}), r["agent"]) for r in rows]

    async def drop(self, work: str) -> bool:
        """The record of a work and what was kept to go on. Its pages stay. Not while it goes on."""
        return bool(await self._all("DELETE FROM works WHERE id = %s AND NOT state = ANY(%s) RETURNING id", (work, list(OPEN))))

    # ── pages ────────────────────────────────────────────────────────────────

    async def put(self, page: dict, w: Work) -> None:
        await self._all("INSERT INTO pages (id, tenant, work_id, thread_id, kind, title, summary, blocks, sources, checks, data, related) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid[])"
                        " ON CONFLICT (id) DO UPDATE SET title = excluded.title, summary = excluded.summary, blocks = excluded.blocks, sources = excluded.sources, checks = excluded.checks,"
                        " data = excluded.data, related = excluded.related",
                        (page["id"], tenancy.current_tenant(), w.id, w.thread_id, page["kind"], _plain(page["title"]), _plain(page["summary"]), Jsonb(_plain(page["blocks"])),
                         Jsonb(_plain(page.get("sources", []))), Jsonb(_plain(page.get("checks", {}))), Jsonb(_plain(page.get("data", {}))), page.get("related", [])))
        for other in page.get("related", []):
            await self._all("UPDATE pages SET related = array_append(related, %(p)s::uuid) WHERE id = %(o)s AND NOT %(p)s::uuid = ANY(related)", {"p": page["id"], "o": other})

    async def page(self, page: str) -> dict | None:
        rows = await self._all(f"SELECT {_CARD}, blocks, sources, checks, data, related::text[] AS related FROM pages WHERE id = %s", (page,))
        return rows[0] if rows else None

    async def cards(self, ids: Sequence[str]) -> list[dict]:
        rows = {r["id"]: card(r) for r in await self._all(f"SELECT {_CARD} FROM pages WHERE id = ANY(%s::uuid[])", (list(ids),))} if ids else {}
        return [rows[i] for i in ids if i in rows]

    async def of_works(self, ids: Sequence[str]) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for r in await self._all(f"SELECT {_CARD} FROM pages WHERE work_id = ANY(%s::uuid[]) ORDER BY created_at", (list(ids),)) if ids else []:
            out.setdefault(r["work_id"], []).append(card(r))
        return out

    async def pages(self, query: str = "", limit: int = 100) -> list[dict]:
        return [card(r) for r in await self._all(f"SELECT {_CARD} FROM pages WHERE %(q)s = '' OR title ILIKE '%%' || %(q)s || '%%' OR summary ILIKE '%%' || %(q)s || '%%'"
                                                 " ORDER BY pinned DESC, created_at DESC LIMIT %(n)s", {"q": query.replace("%", "").replace("_", " ").strip(), "n": limit})]

    async def in_thread(self, thread: str) -> list[dict]:
        """The pages of a conversation with their data, the newest first."""
        return await self._all("SELECT id::text, kind, title, summary, data FROM pages WHERE thread_id = %s ORDER BY created_at DESC LIMIT 12", (thread,))

    async def of_work(self, work: str) -> list[dict]:
        """The pages of a work with their data, the newest first."""
        return await self._all("SELECT id::text, thread_id::text, kind, data FROM pages WHERE work_id = %s ORDER BY created_at DESC, kind", (work,))

    async def pin(self, page: str, pinned: bool) -> bool:
        return bool(await self._all("UPDATE pages SET pinned = %s WHERE id = %s RETURNING id", (pinned, page)))

    async def remove(self, page: str) -> bool:
        gone = bool(await self._all("DELETE FROM pages WHERE id = %s RETURNING id", (page,)))
        if gone:
            await self._all("UPDATE ask_runs SET page_ids = array_remove(page_ids, %(p)s::uuid) WHERE %(p)s::uuid = ANY(page_ids)", {"p": page})
            await self._all("UPDATE pages SET related = array_remove(related, %(p)s::uuid) WHERE %(p)s::uuid = ANY(related)", {"p": page})
        return gone


def card(r: dict) -> dict:
    return {"id": r["id"], "kind": r["kind"], "title": r["title"], "summary": r["summary"], "contents": r["contents"], "pinned": r["pinned"], "threadId": r["thread_id"], "workId": r["work_id"],
            "createdAt": iso_z(r["created_at"])}


def shown(w: Work, pages: list[dict]) -> dict:
    ms = int(((w.ended_at or _now()) - w.started_at).total_seconds() * 1000) if w.started_at else None
    return {"id": w.id, "kind": w.kind, "title": w.title, "state": w.state, "threadId": w.thread_id, "runId": w.begun_by, "doing": w.doing, "steps": w.steps, "notes": w.notes, "reason": w.reason,
            "createdAt": iso_z(w.created_at), "startedAt": iso_z(w.started_at) if w.started_at else None, "endedAt": iso_z(w.ended_at) if w.ended_at else None, "ms": ms, "pages": pages}


def _now():
    from datetime import UTC, datetime
    return datetime.now(UTC)
