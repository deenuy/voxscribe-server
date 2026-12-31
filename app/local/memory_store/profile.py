"""The core profile: the little about the person that every answer is given, held ready (VOX-AGT-024 items 3 and 4).

It is what the shared picture holds (app/local/assembled.py): the name, where they live, what they wrote about themselves, and
the few things they asked to have remembered that were used or said last. The engine makes it ahead of time and keeps it in
its own memory, one for each person, so a spoken turn reads no database for it. The row in `core_profile` is the same text, for
the Memory screen.

    get(app)        the profile, made when there is none or when it went stale. Reads the database: for the beginning of a
                    session and for an answer in writing
    held(app)       the profile as it is held, or None. Reads nothing: for a spoken turn
    restyled(...)   a session's style with the block as it is now, when it changed since the session began
    stale(...)      something about the person changed. A forgotten item is out of the held profile before this returns

A change in memory calls `stale` through the store's own hooks, and the profile is made again beside whatever caused it. When
that fails, the held one stays, without what was forgotten, and a piece of work is left for later (jobs.py). Only with the
switch on (VOXSCRIBE_SHARED_MEMORY, and one Vox with it) and in the personal product. No word of it goes to a log.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from app.local import assembled, epoch, tenancy
from app.local.memory_store import jobs
from app.local.memory_store import records as r
from app.local.memory_store import store as stores
from app.local.memory_store.store import MemoryStore

log = logging.getLogger("app.local.memory")

MOST_FACTS = 8
FACT_CHARS = 160
FACTS_CHARS = 600               # with the rest of the block about 300 tokens
NEWEST = 60                     # of what they stated, the newest that are looked at
FRESH_S = 600.0                 # a held profile older than this is made again when somebody asks for it with time to spare
_LIVES = "lives in"             # the fact that the line about where they live already says

_BLOCK = re.compile(re.escape(assembled.LEAD) + r".*?" + re.escape(assembled.CLOSE), re.S)


@dataclass(frozen=True)
class Held:
    version: int
    name: str = ""
    place: str = ""
    about: str = ""
    saved: str = ""
    facts: tuple[tuple[str, str], ...] = ()         # (the item, its line)
    avatar: str = ""            # the character that Vox wears, its colour, and what the person is to it: for the card (companion/selfcard.py)
    colour: str = ""
    relationship: str = ""
    made: float = 0.0
    built_at: datetime | None = None
    stale: bool = False

    def parts(self) -> dict:
        return {"name": self.name, "place": self.place, "about": self.about, "saved": self.saved, "facts": tuple(line for _, line in self.facts),
                "avatar": self.avatar, "colour": self.colour, "relationship": self.relationship}

    def block(self, modality: str, *, own: bool = True) -> str:
        return assembled.Assembled(modality, datetime.now(UTC), **self.parts()).stable(own=own)

    def card(self):
        return assembled.Assembled(assembled.TEXT, datetime.now(UTC), **self.parts()).card()

    def ids(self) -> frozenset[str]:
        return frozenset(item for item, _ in self.facts)


_HELD: dict[str | None, Held] = {}
_CHANGES: dict[str | None, int] = {}       # how often something about them changed
_MAKING: dict[str | None, asyncio.Task] = {}
_APP: list = []                 # the app, once the engine started: what a change needs to have the profile made again


def on(app) -> bool:
    return assembled.on(app) and bool(getattr(getattr(app.state, "settings", None), "shared_memory", False))


def start(app) -> None:
    _APP[:] = [app]
    stores.CHANGED.append(_changed)
    stores.FORGOTTEN.append(_forgotten)
    jobs.handler("rebuild_profile", lambda app, _payload: build(app))


def stop() -> None:
    for hooks, hook in ((stores.CHANGED, _changed), (stores.FORGOTTEN, _forgotten)):
        if hook in hooks:
            hooks.remove(hook)
    _APP.clear()


class _Core(MemoryStore):
    async def facts(self) -> list[r.Item]:
        async with self._pool.connection() as conn:
            return await self._select(conn, f"{stores.STATED} AND type IN ('semantic', 'pinned_profile')", {"limit": NEWEST})

    async def keep(self, text: str, ids: list[str], only_if: int) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock(conn)
            await self._still(conn, only_if)
            await conn.execute(
                "INSERT INTO core_profile AS p (version, text, item_ids, built_at) VALUES (1, %(text)s, %(ids)s::uuid[], %(now)s)"
                " ON CONFLICT (only_row) DO UPDATE SET version = p.version + (p.text IS DISTINCT FROM excluded.text)::int,"
                " text = excluded.text, item_ids = excluded.item_ids, built_at = excluded.built_at",
                {"text": text, "ids": ids, "now": self._clock()})

    async def row(self) -> dict | None:
        async with self._pool.connection() as conn:
            rows = await stores.rows(conn, "SELECT version, text, item_ids, built_at FROM core_profile")
        return dict(zip(("version", "text", "itemIds", "builtAt"), rows[0], strict=True)) if rows else None

    async def used(self, ids: list[str]) -> None:
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE memory_items SET used_at = %s WHERE id = ANY(%s::uuid[]) AND deleted_at IS NULL", (self._clock(), ids))


def _lines(items: list[r.Item]) -> tuple[tuple[str, str], ...]:
    """What goes in: the pinned first, then what was used or said last. A line that does not fit is left out whole."""
    ranked = sorted((i for i in items if i.predicate != _LIVES),
                    key=lambda i: (i.type != r.PINNED_PROFILE, -(i.used_at or i.created_at).timestamp()))
    lines, left = [], FACTS_CHARS
    for item in ranked:
        line = " ".join(item.content.split())
        if len(lines) < MOST_FACTS and len(line) <= min(FACT_CHARS, left):
            lines.append((item.id, line))
            left -= len(line)
    return tuple(lines)


async def build(app) -> Held | None:
    """Reads the person's settings and what they stated, and holds the result. Raises when the store does not answer: what is
    held stays as it is."""
    if not on(app):
        return None
    tenant = tenancy.current_tenant()
    changes, began = _CHANGES.get(tenant, 0), epoch.now()
    store = _Core.for_app(app)
    then = await store.epoch()
    found = await assembled.parts(app)
    now = Held(version=1, facts=_lines(await store.facts()), made=time.monotonic(), built_at=datetime.now(UTC),
               **{k: found.get(k, "") for k in ("name", "place", "about", "saved", "avatar", "colour", "relationship")})
    if epoch.now() != began:            # what was read may hold what was forgotten meanwhile: it is never held, not even for a moment
        return await build(app)
    before = _HELD.get(tenant)
    same = before is not None and (before.parts(), before.ids()) == (now.parts(), now.ids())
    # Stale already when something changed while this was read: whoever asks next makes it once more.
    held = replace(now, version=1 if before is None else before.version + (not same), stale=_CHANGES.get(tenant, 0) != changes)
    _HELD[tenant] = held
    try:
        await store.keep(held.block(assembled.VOICE, own=False), sorted(held.ids()), then)
    except Exception as exc:  # noqa: BLE001 - the row is for the screen; the answer has what is held
        log.warning("memory: the profile's row was not written error=%s", type(exc).__name__)
    log.info("memory: profile made version=%d facts=%d changed=%s", held.version, len(held.facts), not same)
    return held


async def get(app) -> Held | None:
    """The profile for a session that begins or an answer in writing. With the store away, what is held; None when nothing is."""
    if not on(app):
        return None
    tenant = tenancy.current_tenant()
    held = _HELD.get(tenant)
    if held is not None and not held.stale and time.monotonic() - held.made < FRESH_S:
        return held
    try:
        return await build(app)
    except Exception as exc:  # noqa: BLE001 - an answer without a fresh profile is still an answer
        log.warning("memory: the profile was not made error=%s held=%s", type(exc).__name__, held is not None)
        return held


async def stated(app) -> list[str]:
    """What the person stated about themselves, as it stands now. For an agent that reads a part of it for one piece of work and keeps nothing."""
    return [x.content for x in await _Core.for_app(app).facts()] if on(app) else []


def held(app) -> Held | None:
    """What is held, for a spoken turn. No database."""
    return _HELD.get(tenancy.current_tenant()) if on(app) else None


def restyled(app, style: str) -> str | None:
    """A session's style with the block as it is held now; None when it is the same, when nothing is held or the style has no
    block. A session reads its style once as it begins (VOX-RPL-015 item 3), so this is how a change reaches one that goes on."""
    now = held(app)
    if now is None or not style or (old := _BLOCK.search(style)) is None:
        return None
    block = now.block(assembled.VOICE)
    return None if old.group(0) == block else style[:old.start()] + block + style[old.end():]


async def row(app) -> dict | None:
    return await _Core.for_app(app).row()


def drop() -> None:
    """Nothing is held for this person any more: the next answer that asks makes it."""
    _HELD.pop(tenancy.current_tenant(), None)


def used_soon(app, ids: list[str]) -> None:
    """Marks items as used, beside the turn."""
    if ids and on(app):
        _beside(_Core.for_app(app).used(ids), "used")


def stale(item_id: str | None = None) -> None:
    """Something about the person changed: a session that goes on sees it at its next turn, and the profile is made again."""
    tenant = tenancy.current_tenant()
    _CHANGES[tenant] = _CHANGES.get(tenant, 0) + 1
    if (now := _HELD.get(tenant)) is not None:
        _HELD[tenant] = replace(now, stale=True)
    if _APP and on(_APP[0]) and (tenant not in _MAKING or _MAKING[tenant].done()):
        try:
            _MAKING[tenant] = asyncio.get_running_loop().create_task(_again(_APP[0]), name="memory-profile")
        except RuntimeError:            # no loop: whoever asks next makes it
            pass


def _changed(_item_id: str) -> None:
    stale()


def _forgotten(item: r.Item) -> None:
    """Out of what is held before the store's call returns: its line, and the place when that was it."""
    tenant = tenancy.current_tenant()
    if (now := _HELD.get(tenant)) is not None:
        place = "" if now.place and now.place.casefold() in (item.content or "").casefold() else now.place
        facts = tuple(f for f in now.facts if f[0] != item.id)
        if (place, facts) != (now.place, now.facts):
            _HELD[tenant] = replace(now, place=place, facts=facts, version=now.version + 1)
    stale()


async def _again(app) -> None:
    try:
        for _ in range(3):
            await asyncio.sleep(0.05)   # several changes in one breath make one profile
            if (made := await build(app)) is None or not made.stale:
                break
    except Exception as exc:  # noqa: BLE001 - the held one stays, and the work is left for later
        log.warning("memory: the profile was not made again error=%s", type(exc).__name__)
        await jobs.put(app, "rebuild_profile", key="profile", after_s=60)


def _beside(work, what: str) -> None:
    async def run() -> None:
        try:
            await work
        except Exception as exc:  # noqa: BLE001 - nothing waits for this
            log.warning("memory: %s was not written error=%s", what, type(exc).__name__)

    try:
        task = asyncio.get_running_loop().create_task(run(), name=f"memory-{what}")
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    except RuntimeError:
        work.close()


_TASKS: set[asyncio.Task] = set()
