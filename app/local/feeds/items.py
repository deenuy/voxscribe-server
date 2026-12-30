"""The items of every feed, as they are kept, and what the person follows.

One row is one title in one country: a film can come out on a Friday in one country and a week later in the next, and be on
another service there. `Items.between` gives the rows of a stretch of days; movies.py joins the countries of a title.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime

REGIONS = ("CA", "US", "IN")
COUNTRIES = {"CA": "Canada", "US": "the United States", "IN": "India", "GB": "the United Kingdom", "AU": "Australia"}
CHATTER = ("off", "light", "chatty")
MOST_EACH = 8           # of countries, languages, services and kinds a person can name


@dataclass(frozen=True)
class Item:
    """One title in one country. `providers` are the services' names as the source gives them. A date that the source did
    not state is None and is never guessed."""
    item_id: str
    title: str
    kind: str                       # theatrical, digital or tv
    region: str = ""
    release_date: date | None = None
    language: str = ""
    genres: tuple[str, ...] = ()
    providers: tuple[str, ...] = ()
    rating: float | None = None
    overview: str = ""
    source_url: str = ""
    fetched_at: datetime | None = None


@dataclass(frozen=True)
class Prefs:
    regions: tuple[str, ...] = REGIONS
    languages: tuple[str, ...] = ()
    providers: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    chatter: str = "light"


@dataclass(frozen=True)
class State:
    refreshed_at: datetime | None = None
    tried_at: datetime | None = None
    source: str = ""
    failed: str = ""


@dataclass(frozen=True)
class Slot:
    answer: str = ""
    asked_at: datetime | None = None
    answered_at: datetime | None = None
    known: bool = field(default=False)


def _few(values, upper: bool = False) -> list[str]:
    seen: list[str] = []
    for value in values or ():
        value = " ".join(str(value).split())[:40]
        value = value.upper() if upper else value
        if value and value not in seen:
            seen.append(value)
    return seen[:MOST_EACH]


_COLUMNS = "item_id, title, kind, region, release_date, language, genres, providers, rating, overview, source_url, fetched_at"


class Items:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Items:
        return cls(app.state.store.pool)

    async def put(self, feed: str, items: list[Item], *, source: str) -> int:
        """The feed as it is now: what the source no longer gives is gone."""
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM feed_items WHERE feed = %s", (feed,))
            await self._insert(conn, feed, items)
            await conn.execute(
                "INSERT INTO feed_state (feed, refreshed_at, tried_at, source, failed) VALUES (%s, now(), now(), %s, '')"
                " ON CONFLICT (feed) DO UPDATE SET refreshed_at = now(), tried_at = now(), source = EXCLUDED.source, failed = ''", (feed, source))
        return len(items)

    async def add(self, feed: str, items: list[Item]) -> int:
        """More rows of the same bringing, from a second source."""
        async with self._pool.connection() as conn, conn.transaction():
            await self._insert(conn, feed, items)
        return len(items)

    @staticmethod
    async def _insert(conn, feed: str, items: list[Item]) -> None:
        for it in items:
            await conn.execute(
                f"INSERT INTO feed_items (feed, {_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())"
                " ON CONFLICT (feed, item_id, region) DO UPDATE SET title = EXCLUDED.title, kind = EXCLUDED.kind, release_date = EXCLUDED.release_date,"
                " language = EXCLUDED.language, genres = EXCLUDED.genres, providers = EXCLUDED.providers, rating = EXCLUDED.rating,"
                " overview = EXCLUDED.overview, source_url = EXCLUDED.source_url, fetched_at = now()",
                (feed, it.item_id, it.title[:200], it.kind, it.region, it.release_date, it.language, list(it.genres), list(it.providers),
                 it.rating, it.overview[:600], it.source_url[:500]))

    async def failed(self, feed: str, code: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO feed_state (feed, tried_at, failed) VALUES (%s, now(), %s)"
                " ON CONFLICT (feed) DO UPDATE SET tried_at = now(), failed = EXCLUDED.failed", (feed, code[:60]))

    async def state(self, feed: str) -> State:
        async with self._pool.connection() as conn:
            row = await (await conn.execute("SELECT refreshed_at, tried_at, source, failed FROM feed_state WHERE feed = %s", (feed,))).fetchone()
        return State(*row) if row else State()

    async def between(self, feed: str, first: date, last: date, *, undated: bool = True) -> list[Item]:
        """The rows of these days, and those whose day the source did not state."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                f"SELECT {_COLUMNS} FROM feed_items WHERE feed = %s AND (release_date BETWEEN %s AND %s OR (%s AND release_date IS NULL))"
                " ORDER BY release_date NULLS LAST, rating DESC NULLS LAST, title LIMIT 400", (feed, first, last, undated))).fetchall()
        return [Item(r[0], r[1], r[2], r[3], r[4], r[5], tuple(r[6] or ()), tuple(r[7] or ()), r[8], r[9], r[10], r[11]) for r in rows]

    async def prefs(self) -> Prefs:
        async with self._pool.connection() as conn:
            row = await (await conn.execute("SELECT regions, languages, providers, genres, chatter FROM feed_settings")).fetchone()
        if not row:
            return Prefs()
        return Prefs(tuple(row[0] or REGIONS), tuple(row[1] or ()), tuple(row[2] or ()), tuple(row[3] or ()), row[4] if row[4] in CHATTER else "light")

    async def set_prefs(self, prefs: Prefs) -> Prefs:
        kept = replace(prefs, regions=tuple(r for r in _few(prefs.regions, upper=True) if len(r) == 2 and r.isalpha()) or REGIONS,
                       languages=tuple(v.lower() for v in _few(prefs.languages)), providers=tuple(_few(prefs.providers)),
                       genres=tuple(v.lower() for v in _few(prefs.genres)), chatter=prefs.chatter if prefs.chatter in CHATTER else "light")
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO feed_settings (only_row, regions, languages, providers, genres, chatter) VALUES (TRUE, %s, %s, %s, %s, %s)"
                " ON CONFLICT (only_row) DO UPDATE SET regions = EXCLUDED.regions, languages = EXCLUDED.languages, providers = EXCLUDED.providers,"
                " genres = EXCLUDED.genres, chatter = EXCLUDED.chatter",
                (list(kept.regions), list(kept.languages), list(kept.providers), list(kept.genres), kept.chatter))
        return kept

    # ── what a lookup asked while it ran ─────────────────────────────────────

    async def slot(self, slot: str) -> Slot:
        async with self._pool.connection() as conn:
            row = await (await conn.execute("SELECT answer, asked_at, answered_at FROM lookup_prefs WHERE slot = %s", (slot,))).fetchone()
        return Slot(row[0], row[1], row[2], known=True) if row else Slot()

    async def asked(self, slot: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("INSERT INTO lookup_prefs (slot, asked_at) VALUES (%s, now()) ON CONFLICT (slot) DO UPDATE SET asked_at = now()", (slot,))

    async def answered(self, slot: str, answer: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO lookup_prefs (slot, answer, answered_at) VALUES (%s, %s, now())"
                " ON CONFLICT (slot) DO UPDATE SET answer = EXCLUDED.answer, answered_at = now()", (slot, " ".join(answer.split())[:80]))


def age_s(state: State, now: datetime | None = None) -> float | None:
    """How old the feed is, in seconds, or None when it was never brought."""
    if state.refreshed_at is None:
        return None
    return max(0.0, ((now or datetime.now(UTC)) - state.refreshed_at).total_seconds())
