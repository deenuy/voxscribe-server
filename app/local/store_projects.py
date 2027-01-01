"""Projects: a name, the person's instructions, and what belongs to them (migrations 003, 004 and 042).

A project owns its instructions, its sessions with Ask and its memory: they go when it is deleted. Its files, recordings,
ideas and reminders only belong to it: they stay when it goes. What a session does is in app/local/ask/, what a project
remembers in app/local/memory_store/projects.py. Every statement runs in the tenant's own schema.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from psycopg.rows import dict_row

from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.memory_store.projects import ProjectMemory
from app.local.timefmt import iso_z

SORTS = {"recent": "active_at DESC, p.id", "name": "lower(p.name), p.id", "created": "p.created_at DESC, p.id"}
FILE, RECORDING, IDEA = "file", "recording", "idea"

_PROJECT = """
    SELECT p.*, greatest(p.updated_at, (SELECT max(r.created_at) FROM ask_runs r WHERE r.project_id = p.id),
                         (SELECT max(f.added_at) FROM project_sources f WHERE f.project_id = p.id)) AS active_at,
           (SELECT count(*) FROM ideas i WHERE i.project_id = p.id) AS ideas
    FROM projects p"""

_COUNTS = """
    SELECT (SELECT count(DISTINCT thread_id) FROM ask_runs WHERE project_id = %(p)s) AS sessions,
           (SELECT count(*) FROM project_sources WHERE project_id = %(p)s) AS files,
           (SELECT count(*) FROM meetings WHERE project_id = %(p)s AND origin <> 'wake') AS recordings,
           (SELECT count(*) FROM ideas WHERE project_id = %(p)s) AS ideas,
           (SELECT count(*) FROM reminders WHERE project_id = %(p)s AND status = 'pending') AS reminders,
           (SELECT count(*) FROM memory_items WHERE scope = 'project' AND project_id = %(p)s AND deleted_at IS NULL
                                                AND state <> 'superseded') AS memory"""

# A recording that is still being made or read is not searched yet.
_CONTEXT = """
    SELECT * FROM (
        SELECT 'file' AS kind, s.id, s.name, s.kind AS "sourceKind", s.uri, s.status AS state, s.error, s.chunk_count AS passages, s.bytes, f.added_at AS at
        FROM project_sources f JOIN sources s ON s.id = f.source_id WHERE f.project_id = %(p)s
        UNION ALL
        SELECT 'recording', m.id, m.title, NULL, NULL,
               CASE WHEN m.status = 'done' THEN 'ready' WHEN m.status IN ('recording', 'processing') THEN 'indexing' ELSE 'error' END,
               NULL, NULL, NULL, coalesce(m.started_at::timestamptz, m.created_at::timestamptz)
        FROM meetings m WHERE m.project_id = %(p)s AND m.origin <> 'wake'
        UNION ALL
        SELECT 'idea', i.id, i.title, NULL, NULL, 'ready', NULL, NULL, NULL, i.created_at FROM ideas i WHERE i.project_id = %(p)s
    ) c ORDER BY at DESC NULLS LAST, id LIMIT %(limit)s"""


def _view(row: dict) -> dict:
    return {"id": row["id"], "name": row["name"], "description": row["description"], "parentId": row["parent_id"],
            "createdAt": iso_z(row["created_at"]), "updatedAt": iso_z(row["updated_at"]), "lastActivityAt": iso_z(row["active_at"]),
            "pinned": row["pinned"], "archivedAt": iso_z(row["archived_at"]), "ideaCount": row["ideas"]}


class ProjectStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    async def _all(self, sql: str, params=()) -> list[dict]:
        async with self.pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(sql, params)).fetchall()

    # ── the project itself ───────────────────────────────────────────────────

    async def create_project(self, project_id: str, name: str, description: str | None = None, parent_id: str | None = None) -> dict:
        async with self.pool.connection() as conn:
            await conn.execute("INSERT INTO projects (id, name, description, parent_id, created_at, updated_at) VALUES (%s, %s, %s, %s, now(), now())",
                               (project_id, name, description, parent_id))
            await conn.commit()
        return await self.get_project(project_id)

    async def get_project(self, project_id: str) -> dict:
        """The whole project, its instructions and the counts of what is in it included."""
        rows = await self._all(f"{_PROJECT} WHERE p.id = %s", (project_id,))
        if not rows:
            raise NotFoundError(f"project {project_id} not found")
        return {**_view(rows[0]), "instructions": rows[0]["instructions"], "learns": rows[0]["learns"], "counts": (await self._all(_COUNTS, {"p": project_id}))[0]}

    async def list_projects(self, limit: int = 25, cursor: str | None = None, *, query: str = "", sort: str = "recent",
                            archived: bool = False) -> tuple[list[dict], str | None]:
        """The pinned ones first, then as `sort` says. `cursor` is what the page before gave."""
        if cursor is not None and not cursor.isdecimal():
            raise InvalidRequestError("cursor: not one this engine gave")
        begin = int(cursor or 0)
        like = "%" + query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = await self._all(
            f"{_PROJECT} WHERE p.parent_id IS NULL AND (p.archived_at IS NOT NULL) = %s AND (p.name ILIKE %s OR coalesce(p.description, '') ILIKE %s)"
            f" ORDER BY p.pinned DESC, {SORTS[sort]} LIMIT %s OFFSET %s", (archived, like, like, limit + 1, begin))
        return [_view(r) for r in rows[:limit]], str(begin + limit) if len(rows) > limit else None

    async def update_project(self, project_id: str, **changes) -> dict:
        """Any of name, description, instructions, pinned, archived, learns. A pin is no activity: it does not move the project up."""
        sets, params = [], []
        for key in ("name", "description", "instructions", "pinned", "learns"):
            if key in changes:
                sets.append(f"{key} = %s")
                params.append(changes[key])
        if "archived" in changes:
            sets.append("archived_at = CASE WHEN %s THEN coalesce(archived_at, now()) END")
            params.append(changes["archived"])
        if changes.keys() & {"name", "description", "instructions"}:
            sets.append("updated_at = now()")
        if sets:
            async with self.pool.connection() as conn:
                if changes.get("learns"):           # what was said while it was off is never read
                    await conn.execute("UPDATE ask_runs r SET learned_at = now() FROM projects p WHERE p.id = %s AND NOT p.learns"
                                       " AND r.project_id = p.id AND r.learned_at IS NULL", (project_id,))
                await conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = %s", (*params, project_id))
                await conn.commit()
        return await self.get_project(project_id)

    async def may_go(self, project_id: str) -> None:
        if await self._all("SELECT 1 FROM projects WHERE parent_id = %s", (project_id,)):
            raise ConflictError("cannot delete project with children")

    async def delete_project(self, project_id: str) -> None:
        """The project, its instructions, its sessions and what it remembers, all together. Files, recordings, ideas and reminders stay."""
        await self.may_go(project_id)
        async with self.pool.connection() as conn, conn.transaction():
            await ProjectMemory(self.pool).empty(conn, project_id, datetime.now(UTC))
            await conn.execute("DELETE FROM projects WHERE id = %s", (project_id,))

    async def threads(self, project_id: str) -> list[str]:
        return [str(r["thread_id"]) for r in await self._all("SELECT DISTINCT thread_id FROM ask_runs WHERE project_id = %s", (project_id,))]

    async def session_titles(self, threads: list[str]) -> dict[str, str]:
        """The first question of each of these sessions that is still there."""
        rows = await self._all("SELECT id::text, question FROM ask_runs WHERE id = thread_id AND id::text = ANY(%s)", (threads,))
        return {r["id"]: r["question"] for r in rows}

    # ── its context ──────────────────────────────────────────────────────────

    async def context(self, project_id: str, limit: int = 200) -> list[dict]:
        """Newest first. `bytes` is the size of a file the engine keeps, or can see on its own disk."""
        rows = await self._all(_CONTEXT, {"p": project_id, "limit": limit})
        sizes = await asyncio.to_thread(lambda: [r["bytes"] or (_size(r["uri"]) if r["sourceKind"] == "file" else None) for r in rows])
        return [{**{k: v for k, v in r.items() if k not in ("at", "uri")}, "addedAt": iso_z(r["at"]), "bytes": size} for r, size in zip(rows, sizes, strict=True)]

    async def source_at(self, kind: str, uri: str) -> str | None:
        rows = await self._all("SELECT id FROM sources WHERE kind = %s AND uri = %s", (kind, uri))
        return rows[0]["id"] if rows else None

    async def add(self, project_id: str, kind: str, key: str) -> None:
        """Something the person has already becomes part of the project. NotFoundError when it is not there."""
        async with self.pool.connection() as conn:
            if kind == FILE:
                done = await conn.execute("INSERT INTO project_sources (project_id, source_id) SELECT %s, id FROM sources WHERE id = %s"
                                          " ON CONFLICT (project_id, source_id) DO UPDATE SET added_at = project_sources.added_at", (project_id, key))
            else:
                done = await conn.execute(f"UPDATE {_TABLE[kind]} SET project_id = %s WHERE id = %s{_NOT_TALK[kind]}", (project_id, key))
            if not done.rowcount:
                raise NotFoundError(f"there is no {kind} with that id")
            await conn.commit()

    async def take_out(self, project_id: str, kind: str, key: str) -> None:
        """It leaves the project and is not deleted. Done twice is done once."""
        async with self.pool.connection() as conn:
            if kind == FILE:
                await conn.execute("DELETE FROM project_sources WHERE project_id = %s AND source_id = %s", (project_id, key))
            else:
                await conn.execute(f"UPDATE {_TABLE[kind]} SET project_id = NULL WHERE id = %s AND project_id = %s", (key, project_id))
            await conn.commit()


_TABLE = {RECORDING: "meetings", IDEA: "ideas"}
# A conversation with the assistant is stored as a meeting too, and is no recording.
_NOT_TALK = {RECORDING: " AND origin <> 'wake'", IDEA: ""}


def _size(path: str) -> int | None:
    try:
        return Path(path).stat().st_size
    except OSError:
        return None
