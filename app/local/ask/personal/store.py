"""The rows of personal agents (migration 053), in the tenant's scope, and what each of them did. No word of theirs goes to a log or an event."""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

import yaml
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.errors import ConflictError
from app.local.tools.network import product_mode

SHAPES = ("circle", "pebble", "leaf", "drop", "cloud", "hexagon", "tile", "shield")
COLOURS = ("blue", "teal", "green", "yellow", "orange", "red", "pink", "violet", "brown", "grey")
MOST = 24
_SEEDED = "personalAgentsSeeded"


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    purpose: str
    shape: str = "circle"
    colour: str = "blue"
    avatar: str | None = ""             # an avatar of the app instead of the shape. None, in a change: as it was
    manner: str = ""
    skills: tuple[str, ...] = ()
    leads: bool = False
    places: tuple[str, ...] = ()
    starters: tuple[str, ...] = ()
    preset: str | None = None
    position: int = 0

    @property
    def told(self) -> str:
        """For the one that writes. It stands behind the instructions of the step and gives no right to anything."""
        return (f"\n\nYou write as \"{self.name}\", whose job is: {self.purpose}" + (f" How they want you to write: {self.manner}" if self.manner else "")
                + " This changes the tone and the order only. It never changes what may be stated, what has to be cited, or what you may do.")


# For a query over ask_runs: not a chat with a specialist, which has a memory of its own. What is said there is not read for what Vox remembers.
NOT_A_SPECIALIST = "NOT EXISTS (SELECT 1 FROM personal_agents s WHERE s.id = {0}.agent_id AND s.preset = 'career-scout')"
_LISTS = ("skills", "places", "starters")
_COLUMNS = "id::text, name, purpose, shape, colour, avatar, manner, skills, leads, places, starters, preset, position"


@cache
def _file() -> dict[str, tuple[Agent, bool, str]]:
    out = {}
    for n, r in enumerate(yaml.safe_load((Path(__file__).parent / "presets.yaml").read_text(encoding="utf-8"))):
        key, first, switch = r.pop("key"), r.pop("first"), r.pop("switch", "")
        a = Agent(id="", preset=key, position=n, **{k: tuple(v) if k in _LISTS else v for k, v in r.items()})
        if a.shape not in SHAPES or a.colour not in COLOURS or a.leads and not a.skills:
            raise ValueError(f"the agent {key} has a shape, a colour or skills that there are not")
        out[key] = (a, first, switch)
    return out


@cache
def presets() -> dict[str, tuple[Agent, bool]]:
    """key -> (the agent, whether it is there from the beginning). A file that is wrong stops the start of the engine."""
    return {key: (a, first) for key, (a, first, switch) in _file().items() if not switch}


@cache
def specialists() -> dict[str, tuple[Agent, str]]:
    """key -> (the agent, the setting that switches it on). One of them has work and a memory of its own (ask/scout/). It is there while its
    setting is on and is not shown while it is off; its row and its chats stay either way."""
    return {key: (a, switch) for key, (a, _, switch) in _file().items() if switch}


def _agent(r: dict) -> Agent:
    return Agent(**{k: tuple(v) if k in _LISTS else v for k, v in r.items()})


class Agents:
    def __init__(self, pool, on: Sequence[str] = ()) -> None:
        """`on`: the specialists that are switched on."""
        self._pool, self._on = pool, tuple(on)
        self._shown = f"(preset IS NULL OR preset <> ALL(ARRAY[{', '.join(repr(k) for k in specialists() if k not in self._on)}]::text[]))"       # names of the file, never of a caller

    @classmethod
    def for_app(cls, app) -> Agents:
        settings = getattr(app.state, "settings", None)
        return cls(app.state.store.pool, [k for k, (_, switch) in specialists().items() if getattr(settings, switch, False) and product_mode(app) == "personal"])

    async def _all(self, sql: str, params: Sequence | dict = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    async def all(self) -> list[Agent]:
        """The first time the ready-made ones are put there. One that was deleted does not come back by itself."""
        if await self._all("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING RETURNING key", (_SEEDED, Jsonb(True))):
            for a, first in presets().values():
                if first:
                    await self._insert(a)
        for key in self._on:            # once as well, the first time that it is switched on. One that was deleted stays away
            if await self._all("INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING RETURNING key", (f"{_SEEDED}:{key}", Jsonb(True))):
                await self._insert(specialists()[key][0])
        return [_agent(r) for r in await self._all(f"SELECT {_COLUMNS} FROM personal_agents WHERE {self._shown} ORDER BY position, created_at")]

    async def of_preset(self, key: str) -> Agent | None:
        """The specialist of this name, when it is switched on and there."""
        rows = await self._all(f"SELECT {_COLUMNS} FROM personal_agents WHERE preset = %s AND {self._shown}", (key,))
        return _agent(rows[0]) if rows else None

    async def get(self, agent: str) -> Agent | None:
        rows = await self._all(f"SELECT {_COLUMNS} FROM personal_agents WHERE id = %s AND {self._shown}", (agent,))
        return _agent(rows[0]) if rows else None

    async def _insert(self, a: Agent) -> Agent:
        a = replace(a, id=str(uuid.uuid4()))
        await self._all("INSERT INTO personal_agents (id, tenant, preset, name, purpose, shape, colour, avatar, manner, skills, leads, places, starters, position) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        (a.id, tenancy.current_tenant(), a.preset, a.name, a.purpose, a.shape, a.colour, a.avatar or "", a.manner, list(a.skills), a.leads, list(a.places), list(a.starters), a.position))
        return a

    async def add(self, a: Agent) -> Agent:
        await self.all()                # the ready-made ones come first, also when the person makes one before they have looked at any
        rows = await self._all("SELECT count(*) AS n, coalesce(max(position), 0) + 1 AS next, coalesce(bool_or(lower(name) = lower(%s)), false) AS there FROM personal_agents", (a.name,))
        if rows[0]["there"]:
            raise ConflictError("you have an agent with this name already")
        if rows[0]["n"] >= MOST:
            raise ConflictError(f"{MOST} agents are the most")
        return await self._insert(replace(a, position=rows[0]["next"]))

    async def change(self, agent: str, a: Agent) -> Agent | None:
        try:
            rows = await self._all("UPDATE personal_agents SET name = %s, purpose = %s, shape = %s, colour = %s, avatar = coalesce(%s, avatar), manner = %s, skills = %s, leads = %s, places = %s, starters = %s, changed_at = now()"
                                   f" WHERE id = %s RETURNING {_COLUMNS}", (a.name, a.purpose, a.shape, a.colour, a.avatar, a.manner, list(a.skills), a.leads, list(a.places), list(a.starters), agent))
        except UniqueViolation:
            raise ConflictError("you have an agent with this name already") from None
        return _agent(rows[0]) if rows else None

    async def remove(self, agent: str) -> bool:
        return bool(await self._all("DELETE FROM personal_agents WHERE id = %s RETURNING id", (agent,)))

    async def activity(self, days: int) -> dict[str, dict]:
        """agent -> what it did in these days, counted from the rows that are there anyway. Nothing is recorded for it."""
        rows = await self._all(
            "WITH mine AS (SELECT * FROM ask_runs WHERE agent_id IS NOT NULL AND created_at > now() - make_interval(days => %(d)s)),"
            " worked AS (SELECT m.agent_id, w.state, w.id FROM (SELECT DISTINCT agent_id, work_id FROM mine WHERE work_id IS NOT NULL) m JOIN works w ON w.id = m.work_id)"
            " SELECT a.id::text AS id, count(DISTINCT m.thread_id) AS chats, count(m.id) FILTER (WHERE m.work_id IS NULL OR m.answer IS NOT NULL) AS answers,"
            "  count(m.id) FILTER (WHERE (m.checks->>'answered') = 'false') AS unanswered, count(m.id) FILTER (WHERE m.good) AS good, count(m.id) FILTER (WHERE m.good = false) AS bad,"
            "  (percentile_cont(0.5) WITHIN GROUP (ORDER BY m.latency_ms) FILTER (WHERE m.latency_ms > 0))::int AS \"medianMs\", max(m.created_at) AS \"lastAt\","
            "  coalesce(sum(cardinality(m.page_ids)), 0)::int AS pages,"
            "  (SELECT count(*) FROM worked w WHERE w.agent_id = a.id AND w.state IN ('waiting', 'running')) AS working,"
            "  (SELECT count(*) FROM worked w WHERE w.agent_id = a.id AND w.state IN ('done', 'asking')) AS \"workDone\", (SELECT count(*) FROM worked w WHERE w.agent_id = a.id AND w.state = 'failed') AS \"workFailed\","
            "  (SELECT count(*) FROM routines r WHERE r.state = 'active' AND (r.thread_id IN (SELECT thread_id FROM ask_runs x WHERE x.agent_id = a.id) OR EXISTS (SELECT 1 FROM routine_owners o WHERE o.routine_id = r.id AND o.agent = a.preset))) AS routines"
            " FROM personal_agents a LEFT JOIN mine m ON m.agent_id = a.id GROUP BY a.id", {"d": days})
        return {r.pop("id"): r for r in rows}
