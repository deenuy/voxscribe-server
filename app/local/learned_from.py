"""What Vox learned from a conversation goes with it: the facts, every version that was said in it, with their words, their embedding and the entries of
the memory log about them. Called by forget_conversation.py inside its transaction.

A fact was learned there when a turn of it is its source (memory_lineage), when it was read out of it (source_ref), when the person had it
remembered or put right in it (the receipt in tool_calls), or when it was drawn from such facts and from nothing else. One that was said in another
conversation as well stays, and so does one that the person wrote or corrected on the Memory page: that was no conversation. What is left of an older
version that nothing uses any more goes too, since nobody could see it.
"""
from __future__ import annotations

from app.local.memory_store import forgetting

_HERE = ("m.session_id = ANY(%(sessions)s) OR m.source_ref = ANY(%(sessions)s) OR m.source_ref = ANY(%(turns)s)"
         " OR EXISTS (SELECT 1 FROM memory_lineage l WHERE l.item_id = m.id AND l.relation = 'source' AND l.turn_id = ANY(%(turns)s))"
         " OR EXISTS (SELECT 1 FROM tool_calls c WHERE c.tool IN ('memory.remember', 'memory.correct') AND (c.meeting_id = ANY(%(sessions)s) OR c.turn_id = ANY(%(turns)s))"
         "  AND position(m.id::text IN coalesce(c.result_ref, '')) > 0)")
_ELSEWHERE = ("EXISTS (SELECT 1 FROM memory_lineage l WHERE l.item_id = m.id AND l.relation = 'source' AND NOT l.turn_id = ANY(%(turns)s))"
              " OR EXISTS (SELECT 1 FROM tool_calls c WHERE c.tool = 'memory.remember' AND c.turn_id IS NOT NULL AND NOT c.turn_id = ANY(%(turns)s) AND NOT coalesce(c.meeting_id, '') = ANY(%(sessions)s)"
              "  AND position(m.id::text IN coalesce(c.result_ref, '')) > 0)")


async def _ids(conn, sql: str, params: dict) -> list[str]:
    return [str(row[0]) for row in await (await conn.execute(sql, params)).fetchall()]


async def remove(conn, sessions: list[str], turns: list[str]) -> forgetting.Purge | None:
    """The facts are gone, and whoever has them open is told with what this returns. None: nothing was learned from it. Before the rows of the
    conversation go, which say what came from it."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '.memory', 0))")      # the one that every writer of the memory holds
    gone = await _ids(conn, f"SELECT m.id FROM memory_items m WHERE ({_HERE}) AND NOT ({_ELSEWHERE})", {"sessions": sessions, "turns": turns})
    while gone:
        more = await _ids(conn, "SELECT id FROM memory_items m WHERE NOT id = ANY(%(gone)s::uuid[]) AND (cardinality(cites) > 0 AND cites <@ %(gone)s::uuid[]"
                                " OR state = 'superseded' AND root_id IN (SELECT root_id FROM memory_items WHERE id = ANY(%(gone)s::uuid[]))"
                                "  AND NOT EXISTS (SELECT 1 FROM memory_items o WHERE o.root_id = m.root_id AND o.state <> 'superseded' AND o.deleted_at IS NULL AND NOT o.id = ANY(%(gone)s::uuid[])))", {"gone": gone})
        if not more:
            break
        gone += more
    if not gone:
        return None
    given = {"gone": gone}
    left = "ARRAY(SELECT x FROM unnest({}) x WHERE NOT x = ANY(%(gone)s::uuid[]))"
    await conn.execute("DELETE FROM memory_lineage WHERE item_id = ANY(%(gone)s::uuid[])", given)
    await conn.execute("DELETE FROM memory_events WHERE item_ids <@ %(gone)s::uuid[] AND cardinality(item_ids) > 0", given)
    await conn.execute(f"UPDATE memory_events SET item_ids = {left.format('item_ids')} WHERE item_ids && %(gone)s::uuid[]", given)
    await conn.execute(f"UPDATE memory_uses SET item_ids = {left.format('item_ids')}, kept_ids = {left.format('kept_ids')} WHERE item_ids && %(gone)s::uuid[] OR kept_ids && %(gone)s::uuid[]", given)
    await conn.execute(f"UPDATE memory_items SET cites = {left.format('cites')} WHERE cites && %(gone)s::uuid[]", given)
    await conn.execute("UPDATE memory_items SET supersedes_id = NULL WHERE supersedes_id = ANY(%(gone)s::uuid[])", given)
    await conn.execute("DELETE FROM memory_items WHERE id = ANY(%(gone)s::uuid[])", given)
    await conn.execute("UPDATE core_profile SET text = '', item_ids = '{}'")           # it is made again from what is left
    ((epoch,),) = await (await conn.execute("INSERT INTO memory_state AS s (owner_id, epoch) VALUES (%s, 1) ON CONFLICT (owner_id) DO UPDATE SET epoch = s.epoch + 1 RETURNING epoch",
                                            (forgetting.OWNER,))).fetchall()
    return forgetting.Purge(epoch, tuple(gone), frozenset(turns))
