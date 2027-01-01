"""What is kept of a question: ask_runs, ask_searches and ask_library_reads (migration 041). In the tenant's scope.

The text of a passage is not kept: a source has its kind, its number, title, page and section, and what opens it.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local.ask.project import ARCHIVED
from app.local.errors import ConflictError
from app.local.places.kept import unsaid
from app.local.timefmt import iso_z

RECENT = 60
TYPED, SPOKEN = "text", "voice"         # ask_runs.modality (migration 060)
PREVIEW = 120                           # letters of an answer in a list
_MARKS = re.compile(r"\[\d+\]|```.*?(?:```|$)|[*_`#>|]+|^\s*(?:-|\d+\.)\s+", re.S | re.M)
_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\s]*\)?")


def preview_of(answer: str | None) -> str:
    """How an answer begins, for a list: one line, without marks, numbers of sources and addresses."""
    line = " ".join(_MARKS.sub(" ", _LINK.sub(r"\1", answer or "")).split())
    line = re.sub(r"\s+([.,;:!?])", r"\1", line)
    return line if len(line) <= PREVIEW else line[:PREVIEW].rsplit(" ", 1)[0] + " ..."


class AskStore:
    def __init__(self, pool) -> None:
        self._pool = pool

    async def _all(self, sql: str, params: Sequence = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute(sql, params)).fetchall()

    async def _do(self, sql: str, params: Sequence = ()) -> int:
        async with self._pool.connection() as conn:
            done = await conn.execute(sql, params)
            await conn.commit()
        return done.rowcount

    # ── a run ────────────────────────────────────────────────────────────────

    async def begin(self, run: str, question: str, thread: str | None, sources: Sequence[str], project: str | None = None, *, routine: str | None = None, agent: str | None = None,
                    modality: str = TYPED) -> tuple[str, str | None, str | None]:
        """The question is kept from the start, without an answer, so that leaving the page or a restart never loses it.
        (the thread, its project, who answers). `agent` answers this one question, also in a chat that was begun with another; without it the one it was begun with does. The thread is the one it goes on with, if there is such a one in the project that is
        named, else a new one named after this run. A question that goes on with a session stays in the session's project,
        whether or not the caller says so. All in the one statement, so that a question outside a project asks nothing more.
        Raises ConflictError when the project is archived, and keeps nothing."""
        row = await self._all(
            "INSERT INTO ask_runs (id, thread_id, question, asked_of, project_id, routine_id, agent_id, modality)"
            " SELECT %(run)s::uuid, coalesce(t.thread_id, %(run)s::uuid), %(question)s, %(sources)s, coalesce(%(project)s::text, t.project_id), %(routine)s::uuid,"
            "  coalesce((SELECT id FROM personal_agents WHERE id = %(agent)s::uuid), t.agent_id), %(modality)s"
            " FROM (SELECT 1) one LEFT JOIN LATERAL (SELECT r.thread_id, r.project_id, r.agent_id FROM ask_runs r WHERE r.thread_id = %(thread)s::uuid"
            "  AND (%(project)s::text IS NULL OR r.project_id = %(project)s) ORDER BY r.created_at, r.id LIMIT 1) t ON true"
            " WHERE NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = coalesce(%(project)s::text, t.project_id) AND p.archived_at IS NOT NULL)"
            " RETURNING thread_id::text, project_id, agent_id::text",
            {"run": run, "thread": thread, "project": project, "question": question, "sources": list(sources), "routine": routine, "agent": agent, "modality": modality})
        if not row:
            raise ConflictError(ARCHIVED)
        return row[0]["thread_id"], row[0]["project_id"], row[0]["agent_id"]

    async def save(self, run: str, result: dict, model: str) -> None:
        await self._do("UPDATE ask_runs SET answer = %s, sources = %s, steps = %s, checks = %s, gaps = %s, notices = %s, model = %s, latency_ms = %s,"
                       " blocks = %s, follow_ups = %s, finished_at = now() WHERE id = %s",
                       (_text(unsaid(result["answer"])), Jsonb(result["sources"]), Jsonb(result["steps"]), Jsonb(result["checks"]),
                        result["gaps"], Jsonb(result["notices"]), model, result["ms"], Jsonb(result.get("blocks") or []), Jsonb(result.get("followUps") or []), run))

    async def heard_only(self, run: str, heard: str) -> None:
        """The person spoke into a spoken answer: its row holds what they heard of it (VOX-RPL-006 item 2)."""
        await self._do("UPDATE ask_runs SET answer = %s, interrupted = true WHERE id = %s AND modality = %s", (_text(unsaid(heard)), run, SPOKEN))

    async def cut_short(self, run: str, shown: str) -> None:
        """They wrote again while a reply was being written: its row holds what they saw of it, and the conversation goes on from there."""
        await self._do("UPDATE ask_runs SET answer = %s, interrupted = true, checks = %s, finished_at = now() WHERE id = %s AND answer IS NULL",
                       (_text(unsaid(shown)), Jsonb({"answered": True, "claims": 0, "unsupported": [], "complete": True}), run))

    async def put_closer(self, run: str, text: str) -> None:
        await self._do("UPDATE ask_runs SET closer = %s WHERE id = %s", (text, run))

    async def add_notice(self, run: str, notice: dict) -> None:
        await self._do("UPDATE ask_runs SET notices = notices || %s WHERE id = %s", (Jsonb([notice]), run))

    async def asks_next(self, run: str, follow_ups: list[dict]) -> None:
        await self._do("UPDATE ask_runs SET follow_ups = %s WHERE id = %s", (Jsonb(follow_ups), run))

    async def drop(self, run: str) -> None:
        """An answer of a routine that is not left in the conversation. What was asked of the web for it stays on record, as the routine's."""
        await self._do("UPDATE egress_log e SET cause = 'routine', cause_ref = r.routine_id::text FROM ask_runs r WHERE r.id = %s AND e.cause_ref = r.id::text", (run,))
        await self._do("DELETE FROM ask_runs WHERE id = %s", (run,))

    async def way(self, run: str, intent: str, ack: str) -> None:
        await self._do("UPDATE ask_runs SET intent = %s, ack = %s WHERE id = %s", (intent, ack or None, run))

    async def works(self, run: str, work: str) -> None:
        await self._do("UPDATE ask_runs SET work_id = %s WHERE id = %s", (work, run))

    async def brings(self, run: str, pages: Sequence[str]) -> None:
        await self._do("UPDATE ask_runs SET page_ids = %s::uuid[] WHERE id = %s", (list(pages), run))

    async def put_card(self, run: str, card: dict) -> None:
        await self._do("UPDATE ask_runs SET card = %s WHERE id = %s", (Jsonb(card), run))

    async def pick(self, run: str, key: str) -> tuple[str, dict] | None:
        """(what the option says, what it does), once: a card that was answered or put away gives nothing."""
        rows = await self._all(
            "UPDATE ask_runs SET card = jsonb_set(card, '{chosen}', to_jsonb(%(key)s::text)) WHERE id = %(run)s AND card->>'chosen' IS NULL"
            " AND NOT (card->>'dismissed')::boolean AND card->'options' @> jsonb_build_array(jsonb_build_object('key', %(key)s::text)) RETURNING card", {"run": run, "key": key})
        chosen = next((o for o in rows[0]["card"]["options"] if o["key"] == key), None) if rows else None
        return (chosen["text"], chosen["act"]) if chosen else None

    async def waiting_actions(self, run: str) -> list[dict]:
        """The calendar or reminder actions of a run that wait for their own approval button (answer/actions.py)."""
        return await self._all("SELECT id::text, tool FROM ask_actions WHERE run_id = %s::uuid AND state = 'waiting'", (run,))

    async def dismiss(self, run: str) -> bool:
        return bool(await self._do("UPDATE ask_runs SET card = jsonb_set(card, '{dismissed}', 'true') WHERE id = %s AND card IS NOT NULL AND card->>'chosen' IS NULL", (run,)))

    async def add_steps(self, run: str, steps: list[dict]) -> None:
        await self._do("UPDATE ask_runs SET steps = steps || %s WHERE id = %s", (Jsonb(steps), run))

    async def history(self, thread: str, before: str) -> list[dict]:
        """The last two answers of the conversation, for a question that leans on them."""
        rows = await self._all("SELECT question, CASE WHEN answer_left_out THEN '' ELSE answer END AS answer FROM ask_runs WHERE thread_id = %s AND id <> %s AND NOT left_out AND (checks->>'answered')::boolean"
                               " ORDER BY created_at DESC LIMIT 2", (thread, before))
        return rows[::-1]

    async def lately(self, minutes: int, limit: int, but: str | None = None) -> list[dict]:
        """The last turns of the person's own conversations, typed or spoken, oldest first: what was said a moment ago, for whoever
        answers next. One that nothing was found for counts too: what they said in it was said. Not those of a project, a routine or a
        personal agent, not those of the conversation `but`, and nothing that they asked to have forgotten: neither the turns that held
        it nor the one in which they said so."""
        rows = await self._all(
            "SELECT question, CASE WHEN answer_left_out THEN '' ELSE answer END AS answer, modality FROM ask_runs WHERE created_at > now() - make_interval(mins => %s) AND answer IS NOT NULL"
            " AND NOT left_out AND question !~* '^\\s*(hey vox[ ,]+)?(please[ ,]+)?forget\\s'"
            " AND project_id IS NULL AND routine_id IS NULL AND agent_id IS NULL AND (%s::uuid IS NULL OR thread_id <> %s::uuid) ORDER BY created_at DESC, id LIMIT %s", (minutes, but, but, limit))
        return rows[::-1]

    async def run(self, run: str) -> dict | None:
        rows = await self._all("SELECT * FROM ask_runs WHERE id = %s", (run,))
        return _run(rows[0]) if rows else None

    async def feedback(self, run: str, good: bool | None, reasons: Sequence[str], comment: str) -> bool:
        return bool(await self._do("UPDATE ask_runs SET good = %s, reasons = %s, comment = %s WHERE id = %s AND answer IS NOT NULL",
                                   (good, list(reasons) if good is False else [], (_text(comment) or None) if good is False else None, run)))

    # ── a conversation ───────────────────────────────────────────────────────

    async def thread(self, thread: str) -> list[dict]:
        return [_run(r) for r in await self._all("SELECT * FROM ask_runs WHERE thread_id = %s ORDER BY created_at, id", (thread,))]

    async def context(self, thread: str) -> list[dict]:
        """The same for whoever answers next: without what holds something forgotten since (memory_store/forgetting.py). `thread` is for the screen."""
        rows = await self._all("SELECT *, CASE WHEN answer_left_out THEN '' ELSE answer END AS answer FROM ask_runs WHERE thread_id = %s AND NOT left_out ORDER BY created_at, id", (thread,))
        return [_run(r) for r in rows]

    async def of_turn(self, run: str, turn: str, *, left_out: bool = False) -> None:
        """This row is that spoken turn. `left_out`: something was forgotten while it was answered."""
        await self._do("UPDATE ask_runs SET turn_id = %s, left_out = left_out OR %s WHERE id = %s", (turn, left_out, run))

    async def sessions(self, project: str, limit: int, begin: int = 0) -> list[dict]:
        """The conversations of a project by their first question, the one that was used last first."""
        rows = await self._all(
            "SELECT * FROM (SELECT thread_id::text AS id, (array_agg(question ORDER BY created_at, id))[1] AS title, count(*) AS questions,"
            "  max(created_at) AS at FROM ask_runs WHERE project_id = %s GROUP BY thread_id) s ORDER BY at DESC, id LIMIT %s OFFSET %s", (project, limit, begin))
        return [{**r, "at": iso_z(r["at"])} for r in rows]

    async def recent(self) -> list[dict]:
        """Conversations by their first question, and searches. The pinned ones first, then the newest. One that was held in
        a project names it."""
        rows = await self._all(
            "SELECT * FROM (SELECT 'ask' AS kind, r.id::text, r.question AS text, r.pinned,"
            "  (SELECT max(created_at) FROM ask_runs x WHERE x.thread_id = r.thread_id) AS at,"
            "  r.project_id AS \"projectId\", p.name AS \"projectName\", r.agent_id::text AS \"agentId\", r.modality = 'voice' AS spoken,"
            "  (SELECT left(CASE WHEN x.answer_left_out THEN '' ELSE x.answer END, 600) FROM ask_runs x WHERE x.thread_id = r.thread_id AND x.answer IS NOT NULL AND NOT x.left_out ORDER BY x.created_at DESC, x.id LIMIT 1) AS preview"
            " FROM ask_runs r LEFT JOIN projects p ON p.id = r.project_id WHERE r.id = r.thread_id"
            " UNION ALL SELECT 'search', id::text, query, pinned, created_at, NULL, NULL, NULL, false, NULL FROM ask_searches) items ORDER BY pinned DESC, at DESC LIMIT %s", (RECENT,))
        return [{**r, "at": iso_z(r["at"]), "preview": preview_of(r["preview"])} for r in rows]

    async def pin(self, kind: str, item: str, pinned: bool) -> bool:
        return bool(await self._do(f"UPDATE {_TABLE[kind]} SET pinned = %s WHERE id = %s", (pinned, item)))

    async def remove(self, kind: str, item: str) -> bool:
        """For good: the whole conversation, or the search."""
        return bool(await self._do(f"DELETE FROM {_TABLE[kind]} WHERE {'thread_id' if kind == 'ask' else 'id'} = %s", (item,)))

    async def searched(self, query: str, results: int) -> str:
        """The same words again are the same entry, moved to the top."""
        rows = await self._all("INSERT INTO ask_searches (query, results) VALUES (%s, %s)"
                               " ON CONFLICT (query) DO UPDATE SET results = excluded.results, created_at = now() RETURNING id::text", (_text(query), results))
        return rows[0]["id"]

    async def search(self, item: str) -> str | None:
        rows = await self._all("SELECT query FROM ask_searches WHERE id = %s", (item,))
        return rows[0]["query"] if rows else None


_TABLE = {"ask": "ask_runs", "search": "ask_searches"}


def _text(value: str) -> str:
    return (value or "").replace("\x00", "")       # PostgreSQL text cannot hold NUL


def _run(r: dict) -> dict:
    return {"id": str(r["id"]), "threadId": str(r["thread_id"]), "question": r["question"], "answer": r["answer"], "askedOf": r["asked_of"],
            "sources": r["sources"], "steps": r["steps"], "checks": r["checks"], "gaps": r["gaps"], "notices": r["notices"], "ms": r["latency_ms"],
            "projectId": r["project_id"], "agentId": str(r["agent_id"]) if r["agent_id"] else None, "intent": r["intent"], "ack": r["ack"], "closer": r["closer"], "card": r["card"], "routineId": str(r["routine_id"]) if r["routine_id"] else None, "workId": str(r["work_id"]) if r["work_id"] else None, "pages": [str(p) for p in r["page_ids"]], "blocks": r["blocks"], "followUps": r["follow_ups"], "good": r["good"], "createdAt": iso_z(r["created_at"]),
            "modality": r.get("modality") or TYPED}
