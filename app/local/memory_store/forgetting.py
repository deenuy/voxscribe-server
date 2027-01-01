"""What one forgetting takes, in one transaction (VOX-AGT-024 item 12, migration 069).

    within(...)     called by store.py inside its transaction, with the items that go: the turns that held them are never read again,
                    replies that had them in their instructions lose their answer, notes made from those turns go and are made again from
                    what is left, work that waits to read them is asked for anew, the profile's row is emptied, and the epoch is one higher
    words_only(...) the same for something that was only said and never kept
    Purge           what was taken, for the conversations that are open (app/local/turns/live.py): identifiers, and the telling words, which
                    are held in memory for as long as the purge takes and are written nowhere
    redact(...)     "also delete it from my history": the stored words of those turns are gone too

A turn holds an item when it is the turn it came from, when a reply said it, or by its words: three fifths of the item's telling words,
or, of the last hours, one word of its value ("Lisbon" of "I live in Lisbon"). That takes a turn too many now and then, which costs a
little context and nothing that is remembered. Whoever reads turns for an answer, a note or a lesson leaves out `left_out`.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from app.local.observability import langfuse

log = logging.getLogger("app.local.memory")

OWNER = "owner"                 # the one person of this schema
SOURCE, USED_IN, MENTIONS = "source", "used_in", "mentions"
RECENT_H = 3
LAST_S = 900                    # "delete it from my history too" means a forgetting of the last quarter of an hour
REMOVED = "[removed]"
# A sentence that asks to forget something holds it as well. As a rule of the database, for turns that are written after the forgetting.
REQUEST = r"'^\s*(hey vox[ ,]+)?((ok|okay|please|and|also|so)[ ,]+)*((can|could|will|would) you )?(please )?forget\s'"

_SAYS = re.compile(r"\bi['’]m\b|\b(?:it|he|she|that)['’]s\b|\b(?:is|are|was|were|am|called|named|lives? in|works? (?:as|at|for|in)|likes?|loves?|hates?|prefers?|has|have|had|drives?|plays?|speaks?)\b", re.I)


@dataclass(frozen=True)
class Telling:
    words: tuple[str, ...]
    value: tuple[str, ...]

    def params(self) -> dict:
        return {"words": list(self.words), "value": list(self.value), "need": max(1, -(-len(self.words) * 3 // 5))}


@dataclass(frozen=True)
class Purge:
    epoch: int
    items: tuple[str, ...] = ()
    turns: frozenset[str] = frozenset()         # left out whole
    answers: frozenset[str] = frozenset()       # only the answer
    runs: tuple[str, ...] = ()                  # background runs that were given one of the items
    telling: tuple[Telling, ...] = ()
    log_id: str = ""


def _held(text: str, recent: str) -> str:
    lexemes = f"tsvector_to_array(to_tsvector('english', {text}))"
    return (f"(cardinality(%(words)s::text[]) = 0 AND {recent} OR cardinality(%(words)s::text[]) > 0 AND (cardinality(ARRAY(SELECT unnest({lexemes})"
            f" INTERSECT SELECT unnest(%(words)s::text[]))) >= %(need)s OR {recent} AND {lexemes} && %(value)s::text[]))")


async def _rows(conn, sql: str, params=()) -> list[tuple]:
    return await (await conn.execute(sql, params)).fetchall()


async def telling(conn, contents: Sequence[str]) -> tuple[Telling, ...]:
    from app.local.memory_store.recall import COMMON  # lazy: it reads the store, which calls this

    found = []
    for content in dict.fromkeys(c for c in contents if c):
        m = _SAYS.search(content)
        ((words, value),) = await _rows(conn, "SELECT tsvector_to_array(to_tsvector('english', %s)), tsvector_to_array(to_tsvector('english', %s))",
                                        (content, content[m.end():] if m else content))
        words = [w for w in words if w not in COMMON] or words
        found.append(Telling(tuple(words), tuple(w for w in value if w not in COMMON) or tuple(words)))
    return tuple(dict.fromkeys(found))


async def holding(pool, purge: Purge, texts: Sequence[str]) -> list[bool]:
    """Which of these words, said in a conversation that is open, hold what was forgotten."""
    out = [False] * len(texts)
    if not texts:
        return out
    async with pool.connection() as conn:
        for t in purge.telling:
            for n, held in await _rows(conn, f"SELECT n, {_held('said', 'true')} FROM unnest(%(texts)s::text[]) WITH ORDINALITY AS u (said, n)",
                                       {**t.params(), "texts": list(texts)}):
                out[n - 1] = out[n - 1] or held
    return out


async def _turns(conn, found: Sequence[Telling], linked: Sequence[str], project: str | None) -> tuple[list[tuple], list[tuple]]:
    """(the rows of Ask, the spoken turns) that hold one of these, as (id, conversation, spoken turn or None, whether it was left out before)."""
    asked: dict[str, tuple] = {}
    spoken: dict[str, tuple] = {}
    here = "" if project is None else " AND r.project_id = %(project)s"
    for t in found:
        params = {**t.params(), "project": project, "hours": RECENT_H}
        for row in await _rows(conn, "SELECT r.id::text, r.thread_id::text, r.turn_id, r.left_out FROM ask_runs r WHERE "
                                     + _held("r.question || ' ' || coalesce(r.answer, '')", "r.created_at > now() - make_interval(hours => %(hours)s)") + here, params):
            asked[row[0]] = row
        if project is None:
            for row in await _rows(conn, "SELECT t.id, t.meeting_id, NULL, t.left_out FROM turns t LEFT JOIN LATERAL (SELECT string_agg(text, ' ') AS text FROM replies"
                                         " WHERE meeting_id = t.meeting_id AND turn_n = t.turn_n) p ON true WHERE "
                                         + _held("coalesce(t.user_text, '') || ' ' || coalesce(p.text, '')", "t.started_at::timestamptz > now() - make_interval(hours => %(hours)s)"), params):
                spoken[row[0]] = row
    linked = [*linked, *spoken]
    for row in await _rows(conn, "SELECT id::text, thread_id::text, turn_id, left_out FROM ask_runs WHERE id::text = ANY(%(l)s) OR turn_id = ANY(%(l)s)", {"l": linked}):
        asked[row[0]] = row
    linked += [row[2] for row in asked.values() if row[2]]
    for row in await _rows(conn, "SELECT id, meeting_id, NULL, left_out FROM turns WHERE id = ANY(%s)", (linked,)):
        spoken[row[0]] = row
    return list(asked.values()), list(spoken.values())


async def within(conn, ids: Sequence[str], contents: Sequence[str], seen: Mapping[str, Mapping[str, str]], *, project: str | None = None, history: bool = False) -> Purge:
    """`contents`: the words of the items before they were emptied, every version. `seen`: turn -> {item: relation} of answers that are
    being given or were a moment ago, whose rows may not be written yet."""
    found = await telling(conn, contents)
    links = await _rows(conn, "SELECT turn_id, relation FROM memory_lineage WHERE item_id = ANY(%s::uuid[])", (list(ids),))
    links += [(turn, relation) for turn, given in seen.items() for item, relation in given.items() if item in ids]
    asked, spoken = await _turns(conn, found, [t for t, relation in links if relation != USED_IN], project)
    return await _take(conn, ids, found, asked, spoken, [t for t, relation in links if relation == USED_IN], history)


async def words_only(conn, what: str, *, history: bool = False) -> Purge | None:
    """Something that was said and never kept. None, and nothing changes, when no turn that is still read holds it."""
    found = await telling(conn, [what])
    asked, spoken = await _turns(conn, found, [], None)
    asking = {row[0] for row in await _rows(conn, f"SELECT id::text FROM ask_runs WHERE id::text = ANY(%s) AND question ~* {REQUEST}", ([a[0] for a in asked],))}
    asking |= {row[0] for row in await _rows(conn, f"SELECT id FROM turns WHERE id = ANY(%s) AND user_text ~* {REQUEST}", ([s[0] for s in spoken],))}
    if all(row[3] or row[0] in asking for row in (*asked, *spoken)):
        return None
    return await _take(conn, [], found, asked, spoken, [], history)


async def whole_project(conn, ids: Sequence[str], project: str) -> Purge:
    """Everything that a project remembered: none of its conversations is read again."""
    asked = await _rows(conn, "SELECT id::text, thread_id::text, turn_id, left_out FROM ask_runs WHERE project_id = %s", (project,))
    return await _take(conn, ids, (), asked, [], [], False)


async def _take(conn, ids: Sequence[str], found: tuple[Telling, ...], asked: list[tuple], spoken: list[tuple], used: Sequence[str], history: bool) -> Purge:
    rows, turns = [a[0] for a in asked], [s[0] for s in spoken]
    threads, meetings = list({a[1] for a in asked}), list({s[1] for s in spoken})
    await conn.execute("UPDATE ask_runs SET left_out = true WHERE id::text = ANY(%s)", (rows,))
    await conn.execute("UPDATE turns SET left_out = true WHERE id = ANY(%s)", (turns,))
    answers = await _rows(conn, "UPDATE ask_runs SET answer_left_out = true WHERE NOT left_out AND (id::text = ANY(%(u)s) OR turn_id = ANY(%(u)s)) RETURNING id::text, turn_id", {"u": list(used)})
    # What was made from those turns goes, and is made again from the ones that are left.
    gone = 0
    for t in found or (Telling((), ()),):
        gone += len(await _rows(conn, "UPDATE conversation_notes SET note = NULL, edited = false, at = to_timestamp(0) WHERE note IS NOT NULL AND (NOT edited AND (kind = 'ask' AND ref = ANY(%(threads)s)"
                                      " OR kind = 'voice' AND ref = ANY(%(meetings)s)) OR cardinality(%(words)s::text[]) > 0 AND " + _held("note", "true") + ") RETURNING ref",
                                {**t.params(), "threads": threads, "meetings": meetings}))
        await conn.execute("UPDATE checkins SET state = 'ignored' WHERE state IN ('made', 'shown') AND cardinality(%(words)s::text[]) > 0 AND " + _held("text", "true"), t.params())
    await conn.execute("UPDATE core_profile SET text = '', item_ids = '{}'")
    ((epoch,),) = await _rows(conn, "INSERT INTO memory_state AS s (owner_id, epoch) VALUES (%s, 1) ON CONFLICT (owner_id) DO UPDATE SET epoch = s.epoch + 1 RETURNING epoch", (OWNER,))
    again = await _rows(conn, "DELETE FROM memory_jobs WHERE status <> 'failed' AND payload->>'thread' = ANY(%s) RETURNING type, payload, dedupe_key", (threads,))
    if gone:
        again.append(("summarize", {}, f"summarize:epoch:{epoch}"))
    for kind, payload, key in again:
        await conn.execute("INSERT INTO memory_jobs (type, payload, dedupe_key, run_after, epoch) VALUES (%s, %s::jsonb, %s, now() + interval '1 minute', %s) ON CONFLICT (dedupe_key) DO NOTHING",
                           (kind, json.dumps(payload or {}), key, epoch))
    runs = await _rows(conn, "SELECT DISTINCT j.run_id::text FROM run_journal j JOIN memory_events e ON e.id::text = j.ref_id"
                             " WHERE j.ref_kind = 'memory_event' AND e.operation = 'read' AND e.item_ids && %s::uuid[]", (list(ids),))
    await langfuse.let_go(conn, [*rows, *turns, *used])           # a viewer has the whole instructions of those answers, with what is forgotten in them
    if history:
        await redact(conn, [*rows, *turns])
    await conn.execute("DELETE FROM memory_lineage WHERE item_id = ANY(%s::uuid[])", (list(ids),))
    log_id = str(uuid.uuid4())
    await conn.execute("INSERT INTO forget_log (id, epoch, item_ids, turn_ids) VALUES (%s, %s, %s::uuid[], %s)", (log_id, epoch, list(ids), [*rows, *turns]))
    log.info("memory: forgotten items=%d turns=%d answers=%d notes=%d jobs=%d epoch=%d", len(ids), len({*rows, *turns}), len(answers), gone, len(again), epoch)
    return Purge(epoch, tuple(ids), frozenset([*rows, *turns, *(a[2] for a in asked if a[2])]), frozenset(x for row in answers for x in row if x) | frozenset(used),
                 tuple(row[0] for row in runs), found, log_id)


async def redact(conn, turns: Sequence[str]) -> int:
    """The stored words of these turns, wherever a conversation keeps them, are gone. The rows stay, so that the history shows that
    something was removed there."""
    given = {"t": list(turns), "removed": REMOVED}
    await langfuse.let_go(conn, turns)
    await conn.execute(
        "UPDATE transcript_segments s SET text = %(removed)s FROM turns t WHERE t.id = ANY(%(t)s) AND s.meeting_id = t.meeting_id AND s.text = t.user_text", given)
    await conn.execute(
        "UPDATE delegate_tasks d SET request = %(removed)s, result = NULL FROM turns t WHERE t.id = ANY(%(t)s) AND d.session_id = t.meeting_id"
        " AND length(t.user_text) > 3 AND length(d.request) > 3 AND (position(lower(d.request) in lower(t.user_text)) > 0 OR position(lower(t.user_text) in lower(d.request)) > 0)", given)
    await conn.execute(
        "UPDATE replies p SET text = %(removed)s, played_text = CASE WHEN p.played_text IS NULL THEN NULL ELSE %(removed)s END,"
        " full_text = CASE WHEN p.full_text IS NULL THEN NULL ELSE %(removed)s END FROM turns t WHERE t.id = ANY(%(t)s) AND p.meeting_id = t.meeting_id AND p.turn_n = t.turn_n", given)
    await conn.execute(             # what of it went to somebody else's computer is out of the book too. That something went stays there
        "UPDATE egress_log SET sent = %(removed)s, address = CASE WHEN address IS NULL THEN NULL ELSE %(removed)s END, digest = ''"
        " WHERE cause_ref = ANY(%(t)s) OR turn_id = ANY(%(t)s)", given)
    spoken = await _rows(conn, "UPDATE turns SET user_text = %(removed)s, left_out = true WHERE id = ANY(%(t)s) RETURNING id", given)
    asked = await _rows(
        conn, "UPDATE ask_runs SET question = %(removed)s, answer = CASE WHEN answer IS NULL THEN NULL ELSE %(removed)s END, sources = '[]', steps = '[]', blocks = '[]',"
              " follow_ups = '[]', notices = '[]', gaps = '{}', card = NULL, closer = NULL, ack = NULL, comment = NULL, left_out = true"
              " WHERE id::text = ANY(%(t)s) OR turn_id = ANY(%(t)s) RETURNING id", given)
    log.info("memory: removed from the history rows=%d turns=%d", len(asked), len(spoken))
    return len(asked) + len(spoken)


async def redact_last(conn) -> int:
    """What the last forgetting left in the history. 0 when there was none in the last quarter of an hour."""
    found = await _rows(conn, "SELECT turn_ids FROM forget_log WHERE at > now() - make_interval(secs => %s) ORDER BY at DESC, epoch DESC LIMIT 1", (LAST_S,))
    return await redact(conn, found[0][0]) if found else 0


async def link(pool, turn_id: str, given: Mapping[str, str]) -> None:
    """Which items this turn came to hold, and how. Never raises: `seen` has it for the next minutes."""
    if not given:
        return
    try:
        async with pool.connection() as conn:
            await conn.execute("INSERT INTO memory_lineage (item_id, turn_id, relation) SELECT i, %s::text, x FROM unnest(%s::uuid[], %s::text[]) AS u (i, x)"
                               " WHERE EXISTS (SELECT 1 FROM memory_items m WHERE m.id = i AND m.deleted_at IS NULL) ON CONFLICT DO NOTHING",
                               (turn_id, list(given), list(given.values())))
            await conn.commit()
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("memory: where an item was used was not written down error=%s", type(exc).__name__)
