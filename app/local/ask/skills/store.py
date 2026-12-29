"""The skills there are (VOX-SKL-003): those that come with VoxScribe, from files, and those of the person, from rows (migration 052), in the tenant's scope."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.ask.skills.format import Skill, SkillFault, parse

log = logging.getLogger("app.local.ask.skills.store")

MOST = 40                   # of the person
VERSIONS = 20               # of one skill. The oldest go first
WRITTEN, IMPORTED = "written", "imported"
_LIBRARY = Path(__file__).parent / "library"


@dataclass(frozen=True)
class Kept:
    skill: Skill
    text: str
    own: bool
    active: bool
    origin: str = WRITTEN
    file: str | None = None
    notes: tuple[str, ...] = ()
    version: int = 1


@cache
def library() -> dict[str, tuple[Skill, str]]:
    """A file that is wrong stops the start of the engine, and is not discovered in the middle of a work."""
    out = {}
    for file in sorted(_LIBRARY.glob("*/SKILL.md")):
        text = file.read_text(encoding="utf-8")
        skill = parse(text)
        if skill.name != file.parent.name:
            raise ValueError(f"the folder {file.parent.name} holds the skill {skill.name}")
        out[skill.name] = (skill, text)
    return out


_ROW = "name, body, active, origin, file, notes, version"


def _kept(r: dict) -> Kept:
    return Kept(parse(r["body"]), r["body"], True, r["active"], r["origin"], r["file"], tuple(r["notes"]), r["version"])


class Skills:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Skills:
        return cls(app.state.store.pool)

    async def _all(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            done = await conn.execute(sql, params)
            rows = await done.fetchall() if done.description else []
            await conn.commit()
        return rows

    async def all(self) -> list[Kept]:
        """Ours first, then the person's by title. One of theirs that an older engine took and this one cannot read is left out and logged by its number."""
        rows = {r["name"]: r for r in await self._all(f"SELECT {_ROW} FROM skills ORDER BY name")}
        out = [Kept(skill, text, False, rows[name]["active"] if name in rows else True) for name, (skill, text) in library().items()]
        unread = 0
        for name, r in rows.items():
            if name in library() or r["body"] is None:
                continue
            try:
                out.append(_kept(r))
            except SkillFault:
                unread += 1
        if unread:
            log.warning("skills: some could not be read count=%d", unread)
        return out

    async def get(self, name: str) -> Kept | None:
        return next((k for k in await self.all() if k.skill.name == name), None)

    async def put(self, text: str, *, instead_of: str | None = None, files: list[dict] | None = None, file: str | None = None, notes: tuple[str, ...] = ()) -> Kept:
        """Stores one of the person's own as a new version. Raises SkillFault. `instead_of`: the name it had before, when its title may have changed. `files`: what came with it;
        None keeps what the last version had. `file`: it was brought in from elsewhere, so it is off until the person turns it on."""
        text = text.replace("\x00", "")
        skill = parse(text)
        if skill.name in library():
            raise SkillFault(f"\"{library()[skill.name][0].title}\" comes with VoxScribe. Give yours another title.")
        known = {r["name"] for r in await self._all("SELECT name FROM skills WHERE body IS NOT NULL")}
        if skill.name in known and skill.name != instead_of:
            raise SkillFault(f"You have a skill with the title \"{skill.title}\" already.")
        if skill.name not in known and instead_of not in known and len(known) >= MOST:
            raise SkillFault(f"You have {MOST} skills, and that is as many as I keep. Delete one first.")
        tenant, brought = tenancy.current_tenant(), file is not None
        async with self._pool.connection() as conn:             # one transaction: a skill is never there without its version
            conn.row_factory = dict_row
            if instead_of is not None and instead_of != skill.name:
                await conn.execute("UPDATE skills SET name = %s WHERE name = %s", (skill.name, instead_of))
            row = await (await conn.execute(f"INSERT INTO skills (tenant, name, body, active, origin, file, notes) VALUES (%(t)s, %(n)s, %(b)s, %(on)s, %(o)s, %(f)s, %(notes)s) ON CONFLICT (name) DO UPDATE SET body = excluded.body,"
                                            " version = skills.version + 1, changed_at = now(), active = skills.active AND NOT %(new)s, origin = CASE WHEN %(new)s THEN excluded.origin ELSE skills.origin END,"
                                            f" file = coalesce(excluded.file, skills.file), notes = CASE WHEN %(new)s THEN excluded.notes ELSE skills.notes END RETURNING {_ROW}",
                                            {"t": tenant, "n": skill.name, "b": text, "on": not brought, "o": IMPORTED if brought else WRITTEN, "f": file, "notes": list(notes), "new": brought})).fetchone()
            if files is None:
                last = await (await conn.execute("SELECT files FROM skill_versions WHERE skill = %s ORDER BY number DESC LIMIT 1", (skill.name,))).fetchone()
                files = last["files"] if last else []
            await conn.execute("INSERT INTO skill_versions (skill, number, tenant, body, files) VALUES (%s, %s, %s, %s, %s)", (skill.name, row["version"], tenant, text, Jsonb(files)))
            await conn.execute("DELETE FROM skill_versions WHERE skill = %s AND number <= %s", (skill.name, row["version"] - VERSIONS))
            await conn.commit()
        return _kept(row)

    async def versions(self, name: str) -> list[dict]:
        """The newest first: {number, created_at, files}, the last a list of paths."""
        return await self._all("SELECT number, created_at, coalesce(jsonb_path_query_array(files, '$[*].path'), '[]') AS files FROM skill_versions WHERE skill = %s ORDER BY number DESC", (name,))

    async def version(self, name: str, number: int | None = None) -> dict | None:
        """{number, body, files} of one version, or of the one that is used now."""
        rows = await self._all("SELECT number, body, files FROM skill_versions WHERE skill = %(s)s AND (%(n)s::int IS NULL OR number = %(n)s) ORDER BY number DESC LIMIT 1", {"s": name, "n": number})
        return rows[0] if rows else None

    async def back_to(self, name: str, number: int) -> Kept | None:
        """An earlier text as a new version, so that nothing is lost."""
        old = await self.version(name, number)
        return await self.put(old["body"], instead_of=name, files=old["files"]) if old else None

    async def turn(self, name: str, active: bool) -> bool:
        if name in library():
            await self._all("INSERT INTO skills (tenant, name, active) VALUES (%s, %s, %s) ON CONFLICT (name) DO UPDATE SET active = excluded.active, changed_at = now()", (tenancy.current_tenant(), name, active))
            return True
        return bool(await self._all("UPDATE skills SET active = %s, changed_at = now() WHERE name = %s AND body IS NOT NULL RETURNING name", (active, name)))

    async def remove(self, name: str) -> bool:
        """One of the person's own, for good. Work that was begun with it goes on: it has its text with it."""
        return bool(await self._all("DELETE FROM skills WHERE name = %s AND body IS NOT NULL RETURNING name", (name,)))
