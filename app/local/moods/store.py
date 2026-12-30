"""The settings of the moods, the profiles the person changed, and each change they made (migration 064)."""
from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

from app.local.moods import profiles as p
from app.local.moods import schedule as sch
from app.local.moods.resolve import Settings

MOST_OWN = 12               # moods the person made themselves
_SETTINGS = "auto, charm, charm_level, charm_aloud, discreet, override_mood, override_until, weekday, weekend"
_MAY_SET = frozenset({"auto", "charm", "charm_level", "charm_aloud", "discreet", "override_mood", "override_until", "weekday", "weekend"})


class Moods:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Moods:
        return cls(app.state.store.pool)

    async def _all(self, sql: str, params=()) -> list:
        async with self._pool.connection() as conn:
            return await (await conn.execute(sql, params)).fetchall()

    async def _do(self, sql: str, params=()) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(sql, params)

    async def profiles(self) -> dict[str, p.Mood]:
        """The nine of the engine, each as the person changed it, and the ones they made."""
        found = dict(p.DEFAULTS)
        for mood_id, profile in await self._all("SELECT id, profile FROM mood_profiles ORDER BY changed_at"):
            if isinstance(profile, dict):
                found[mood_id] = p.from_dict(mood_id, profile, p.DEFAULTS.get(mood_id))
        return found

    async def put_profile(self, mood: p.Mood) -> None:
        await self._do("INSERT INTO mood_profiles (id, profile) VALUES (%s, %s) ON CONFLICT (id) DO UPDATE SET profile = EXCLUDED.profile, changed_at = now()",
                       (mood.id, Jsonb(p.to_dict(mood))))

    async def drop_profile(self, mood_id: str) -> None:
        """One of the engine's is as in code again; one of the person's is gone."""
        await self._do("DELETE FROM mood_profiles WHERE id = %s", (mood_id,))

    async def own_count(self) -> int:
        rows = await self._all("SELECT id FROM mood_profiles")
        return sum(1 for (mood_id,) in rows if mood_id not in p.DEFAULTS)

    async def settings(self, known: set[str] | None = None) -> Settings:
        rows = await self._all(f"SELECT {_SETTINGS} FROM mood_settings")
        if not rows:
            return Settings()
        auto, charm, level, aloud, discreet, mood, until, weekday, weekend = rows[0]
        known = known or set(p.DEFAULTS)
        return Settings(auto, charm, level, aloud, discreet, mood, until,
                        sch.cleaned(weekday, known) or sch.WEEKDAY, sch.cleaned(weekend, known) or sch.WEEKEND)

    async def set(self, **columns) -> None:
        assert set(columns) <= _MAY_SET
        if not columns:
            return
        names = list(columns)
        values = [Jsonb(sch.as_json(columns[n])) if n in ("weekday", "weekend") else columns[n] for n in names]
        await self._do(
            f"INSERT INTO mood_settings (only_row, {', '.join(names)}) VALUES (TRUE, {', '.join(['%s'] * len(names))})"
            f" ON CONFLICT (only_row) DO UPDATE SET {', '.join(f'{n} = EXCLUDED.{n}' for n in names)}", tuple(values))

    async def changed(self, local: datetime, was: str, became: str, by: str) -> None:
        await self._do("INSERT INTO mood_changes (local_min, weekend, was, became, by) VALUES (%s, %s, %s, %s, %s)",
                       (local.hour * 60 + local.minute, sch.is_weekend(local), was or "", became, by))

    async def often(self, days: int = 14, at_least: int = 3) -> list[tuple[bool, str, str, int, int]]:
        """(weekend, from, to, the hour, how often): what the person changed by hand at least this often in the same hour, lately."""
        rows = await self._all(
            "SELECT weekend, was, became, local_min / 60 AS hour, count(*) FROM mood_changes"
            " WHERE at > now() - make_interval(days => %s) AND was <> '' AND became NOT IN ('auto', 'less', 'no_flirt', 'discreet') AND was <> became"
            " GROUP BY weekend, was, became, local_min / 60 HAVING count(*) >= %s ORDER BY count(*) DESC LIMIT 5", (days, at_least))
        return [(bool(w), str(a), str(b), int(h), int(n)) for w, a, b, h, n in rows]
