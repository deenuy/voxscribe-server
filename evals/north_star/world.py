"""The invented life in which the questions are asked: what is put into the throwaway engine beside the calendar, the reminders and the promises of the sandbox.

A world is a YAML file. The small one of evals/voxscribe_ab is enough for the questions in this repository; a longer one can be given with --world.
"""
from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from app.local.ask import graph, web
from app.local.memory_store import records as r
from app.local.memory_store.store import MemoryStore
from app.local.people import People
from app.local.personal_style.store import Styles
from app.local.personal_style.words import Style
from app.local.tools import web_search
from tests.devices_fakes import FakeMac, todo

STYLE = {"about": "I lead a small data team and I am learning the accordion.", "manner": "Be warm and brief.", "greetings": "warm"}
PERSON = {"name": "Mara Quist", "given_name": "Mara", "family_name": "Quist"}


class PretendWeb:
    """In the place of the search and of the pages. Nothing goes out."""

    def __init__(self, rows: list[Mapping]) -> None:
        self.rows, self.sent = rows, []

    async def search(self, query: str):
        self.sent.append(query)
        return web_search.Results([(p["title"], p["url"], p["text"][:300]) for p in self.rows if p["word"].casefold() in query.casefold()])

    async def read(self, urls, **_):
        texts = {p["url"]: p["text"] for p in self.rows}
        return [texts.get(url, "") for url in urls]

    def put_in(self) -> None:
        async def there() -> bool:
            return True
        web_search.search, web_search.is_reachable, web.read_all = self.search, there, self.read


def at_time(clock: str | None, zone) -> None:
    """From now on the engine's clock begins at this time of today and goes on from there: what is right at half past seven is wrong in the evening."""
    ahead = timedelta(0)
    if clock:
        now = datetime.now(zone)
        hour, minute = map(int, clock.split(":"))
        ahead = now.replace(hour=hour, minute=minute, second=0, microsecond=0) - now

    class Then(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + ahead
    graph.datetime = Then if clock else datetime
    return Then.now


def with_occasions(life: Mapping) -> dict:
    """Birthdays and the like stand in the calendar, as whole days."""
    days = [{"id": o["id"], "title": o["title"], "day": o["day"], "all_day": True, "calendar": "Birthdays"} for o in life.get("occasions", ())]
    return {**life, "calendar": [*life["calendar"], *days]}


async def fill(app, world: Mapping, now: datetime) -> None:
    """The person, how they like to be spoken to, their projects, what Vox was told and what was said before."""
    person = PERSON | dict(world.get("person") or {})
    await People.for_app(app).write(display_name=person["name"], given_name=person["given_name"], family_name=person["family_name"], email="mara@example.org")
    style = STYLE | dict(world.get("style") or {})
    await Styles.for_app(app).save(Style(**{"preferred_name": person["given_name"], **style}))
    pool, memory = app.state.store.pool, MemoryStore.for_app(app)

    async def do(sql: str, *values) -> None:
        async with pool.connection() as conn:
            await conn.execute(sql, values)
            await conn.commit()
    for p in world.get("projects", ()):
        await do("INSERT INTO projects (id, name, instructions, created_at, updated_at) VALUES (%s, %s, %s, now(), now())", p["id"], p["name"], p.get("instructions", ""))
        for m in p.get("memory", ()):
            item = await memory.write(r.NewItem(scope=r.PROJECT, type=r.SEMANTIC, content=m["text"], source_kind=r.OWNER, project_id=p["id"], kind=m.get("kind", "fact")), flagged=False)
            await do("UPDATE memory_items SET created_at = %s WHERE id = %s", now - timedelta(days=m.get("days_ago", 1)), item.id)
    for m in world.get("memory", ()):
        item = await memory.write(r.NewItem(scope=r.PERSON, type=r.SEMANTIC, content=m["text"], source_kind=r.OWNER), flagged=False)
        await do("UPDATE memory_items SET created_at = %s, state = CASE WHEN %s THEN 'superseded' ELSE state END WHERE id = %s", now - timedelta(days=m.get("days_ago", 1)), bool(m.get("replaced_by")), item.id)
    for s in world.get("said", ()):
        when, run = now - timedelta(days=s.get("days_ago", 1)), str(uuid.uuid4())
        await do("INSERT INTO ask_runs (id, thread_id, question, answer, checks, project_id, created_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                 run, run, s["question"], s["answer"], Jsonb({"answered": True, "complete": True, "claims": 0, "supported": 0, "unsupported": []}), s.get("project"), when, when)


def to_dos(http, world: Mapping) -> FakeMac:
    """Things on a pretend Mac: the open tasks and the lists of the world."""
    mac = FakeMac(http)
    tasks = [todo(t["title"], project=t.get("project")) for t in world.get("tasks", ()) if "done_days_ago" not in t]
    mac.lists = {"anytime": tasks, "today": tasks[:3], "inbox": []}
    for t in tasks:
        if t["project"]:
            mac.lists.setdefault(t["project"], []).append(t)
    for name, rows in (world.get("lists") or {}).items():
        mac.lists[name.capitalize()] = mac.lists[name] = [todo(row) for row in rows]
    return mac


async def forget_new(app, kept: set[str]) -> None:
    """What one question was told is not there for the next."""
    async with app.state.store.pool.connection() as conn:
        await conn.execute("DELETE FROM memory_items WHERE NOT id::text = ANY(%s)", (list(kept),))
        await conn.commit()


async def memories(app) -> set[str]:
    async with app.state.store.pool.connection() as conn:
        return {row[0] for row in await (await conn.execute("SELECT id::text FROM memory_items")).fetchall()}
