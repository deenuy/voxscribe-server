"""The receipt: which remembered items an answer used, and what was kept in it (migration 046, VOX-AGT-023 item 6).

What counts as used is what can be shown, and never a guess of a model:

    cited      Ask cites the item
    read_out   a rule read the item to the person
    in_words   the reply model was given the item, and a telling word of it that was not in the question is in the reply.
               An item that was only given counts as found and not as used
    kept       nothing was used, and something was stored

A spoken answer collects this while it is made, in memory and without an item's words beyond that word list, and it is written
with the answer's other records, after the last sentence: the first spoken word waits for nothing.
"""
from __future__ import annotations

import logging
import re
import uuid
from collections import OrderedDict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from app.local import tenancy
from app.local.memory_store import records as r
from app.local.memory_store.store import MemoryStore, _rows

log = logging.getLogger("app.local.memory.uses")

CITED, READ_OUT, IN_WORDS, KEPT = "cited", "read_out", "in_words", "kept"
MOST_ANSWERS = 200              # of one conversation, the newest
_MOST_OPEN = 256                # answers under way in the whole engine


@dataclass
class _Open:
    """What the answer under way was given."""

    read_out: list[str] = field(default_factory=list)
    given: list[tuple[str, frozenset[str]]] = field(default_factory=list)       # an item, and its words that would show its use
    kept: list[str] = field(default_factory=list)


_open: OrderedDict[tuple[str | None, str], _Open] = OrderedDict()


def _of(turn_id: str | None) -> _Open:
    """A turn without an id is written down nowhere: what is noted on it goes nowhere."""
    if turn_id is None:
        return _Open()
    key = (tenancy.current_tenant(), turn_id)
    while len(_open) >= _MOST_OPEN and key not in _open:
        _open.popitem(last=False)
    return _open.setdefault(key, _Open())


def _words(text: str, but: Collection[str] = ()) -> frozenset[str]:
    """Words by their first five letters, so that "walnut" and "walnuts" are one."""
    found = re.findall(r"\w+", text.casefold())
    return frozenset(w[:5] for w in found if (len(w) > 2 or w.isdigit()) and w not in but and w[:5] not in but)


def read_out(turn_id: str | None, items: Sequence[r.Item]) -> None:
    _of(turn_id).read_out += [i.id for i in items]


def given(turn_id: str | None, items: Sequence[r.Item], question: str, common: Collection[str]) -> None:
    """`common`: words that show nothing."""
    asked = _words(question)
    _of(turn_id).given += [(i.id, _words(i.content, common) - asked) for i in items]


def kept(turn_id: str | None, item_id: str | None) -> None:
    if item_id is not None:
        _of(turn_id).kept.append(item_id)


def forget(tenant: str | None) -> None:
    """Their answers under way are let go, before their data is erased."""
    for key in [k for k in _open if k[0] == tenant]:
        del _open[key]


async def write_down(pool, *, session_id: str, turn_id: str, reply: str, passed: bool) -> None:
    """Called once the answer has been given. Never raises: the answer stands without its receipt."""
    turn = _open.pop((tenancy.current_tenant(), turn_id), None)
    if turn is None:
        return
    said = _words(reply)
    in_words = [item for item, telling in turn.given if telling & said]
    told = turn.read_out if passed and reply else []
    await note(pool, Use(rule=READ_OUT if told else IN_WORDS if in_words else KEPT, session_id=session_id, turn_id=turn_id, found=len(turn.read_out) + len(turn.given),
                         item_ids=(*told, *in_words), kept_ids=tuple(turn.kept)))


@dataclass(frozen=True)
class Use:
    rule: str
    session_id: str
    turn_id: str | None = None
    run_id: str | None = None
    agent: str = r.ENGINE
    found: int = 0
    item_ids: tuple[str, ...] = ()
    kept_ids: tuple[str, ...] = ()


async def note(pool, use: Use) -> None:
    """One row, when there is something to tell. Never raises."""
    if not use.item_ids and not use.kept_ids:
        return
    try:
        await Uses(pool).note(use)
    except Exception as exc:  # noqa: BLE001 - the answer stands without its receipt
        log.warning("memory: a use was not written down error=%s", type(exc).__name__)


@dataclass(frozen=True)
class Receipt:
    """Of one answer. Each item as it is now: corrected since, it is the corrected one."""

    answer: str
    used: list[r.Item]
    kept: list[r.Item]
    forgotten: int                  # used or kept, and gone since


class Uses(MemoryStore):
    async def note(self, use: Use) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO memory_uses (id, tenant, session_id, turn_id, run_id, agent, looked, rule, found, item_ids, kept_ids, at)"
                " VALUES (%s, %s, %s, %s, %s, %s, TRUE, %s, %s, %s::uuid[], %s::uuid[], %s)",
                (str(uuid.uuid4()), tenancy.current_tenant(), use.session_id, use.turn_id, use.run_id, use.agent, use.rule, use.found,
                 list(dict.fromkeys(use.item_ids)), list(dict.fromkeys(use.kept_ids)), self._clock()))
            await conn.commit()

    async def of_session(self, session_id: str) -> list[Receipt]:
        async with self._pool.connection() as conn, conn.transaction():
            rows = await _rows(conn, "SELECT coalesce(run_id, turn_id), item_ids, kept_ids FROM memory_uses WHERE session_id = %s"
                                     " ORDER BY at DESC, id LIMIT %s", (session_id, MOST_ANSWERS))
            ids = sorted({str(i) for _, used, kept_ in rows for i in (*used, *kept_)})
            if not ids:
                return []
            roots = {str(i): str(root) for i, root in await _rows(conn, "SELECT id, root_id FROM memory_items WHERE id = ANY(%s::uuid[])", (ids,))}
            chain = await self._select(conn, "deleted_at IS NULL AND state <> 'superseded' AND root_id = ANY(%(roots)s::uuid[])",
                                       {"roots": sorted(set(roots.values())), "limit": None})
            now = {i.root_id: i for i in reversed(chain)}           # the newest of a chain is put in last
            await self._event(conn, r.OWNER, "read", [i.id for i in now.values()], self._clock())

        def shown(found: Sequence) -> list[r.Item]:
            return list({i.id: i for x in found if (i := now.get(roots.get(str(x)))) is not None}.values())
        return [Receipt(answer, shown(used), shown(kept_), sum(roots.get(str(i)) not in now for i in {*used, *kept_})) for answer, used, kept_ in rows]

    async def counts(self, since: datetime) -> dict[str, int]:
        """In how many answers each item was used since then, by the root of its versions."""
        async with self._pool.connection() as conn:
            rows = await _rows(conn, "SELECT m.root_id, count(DISTINCT u.id) FROM memory_uses u CROSS JOIN LATERAL unnest(u.item_ids) AS i (id)"
                                     " JOIN memory_items m ON m.id = i.id WHERE u.at >= %s AND m.deleted_at IS NULL GROUP BY 1", (since,))
        return {str(root): count for root, count in rows}

    async def forget_session(self, session_id: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("DELETE FROM memory_uses WHERE session_id = %s", (session_id,))
            await conn.commit()
