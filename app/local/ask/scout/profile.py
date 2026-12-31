"""What Career Scout looks for, in versions (migration 083, career_profile). A change is a new row and going back is one as well, so that each
time of its work can say with which version it was done, and nothing that it learned is lost.

    first(...)      version 1, from the instruction of its routine: the kinds of role, the field, the places. Nothing about the person
    change(...)     one word added to a list or taken out of it, after the person said yes
    edit(...)       all of it, as the person wrote it on the agent's page
    back_to(...)    a version from before, as the newest one

The facts of the person's career stay where they are: in the routine's instruction and in what Vox remembers. `career_facts` reads those of
them that are about work, for the local model, and keeps none.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.local import tenancy
from app.local.ask import offline
from app.local.ask.routines import places, research
from app.local.ask.scout.judge import USUAL

BEGUN, SAID, EDITED, LEARNED, ROLLED_BACK = "begun", "said", "edited", "learned", "rolled_back"
LISTS = ("dealbreakers", "must_haves", "likes")
LEAST, MOST = 0.5, 2.0          # a weight, as a factor on the usual one
MOST_WORDS, MOST_EACH = 6, 20
_WORK = re.compile(r"\b(?:work\w*|engineer\w*|develop\w*|found\w*|lead\w*|led|manag\w*|experience\w*|years?|degree|universit\w+|college|phd|masters?|visa|citizen\w*|permit|green card|relocat\w+|"
                   r"startups?|jobs?|roles?|career|skills?|salary|equity|company|companies|built|teams?)\b", re.I)


@dataclass(frozen=True)
class Profile:
    version: int
    targets: dict = field(default_factory=dict)             # {roles, fields, places, likes}
    must_haves: tuple[str, ...] = ()
    dealbreakers: tuple[str, ...] = ()
    weights: dict = field(default_factory=dict)             # a factor for each of judge.USUAL. Missing: 1
    source: str = BEGUN
    why: str = ""
    created_at: datetime | None = None

    def as_dict(self) -> dict:
        """What a graph keeps between two steps."""
        return {"version": self.version, "targets": self.targets, "must_haves": list(self.must_haves), "dealbreakers": list(self.dealbreakers), "weights": self.weights}

    def of(self, name: str) -> list[str]:
        return list(self.targets.get("likes", [])) if name == "likes" else list(getattr(self, name))


def clean(term: str) -> str:
    """One word of a list, as it is kept."""
    return " ".join(re.sub(r"[^\w\s&+./-]", " ", term).split()[:MOST_WORDS]).strip(" .-").lower()[:60]


def cleaned(terms: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(x for t in terms if len(x := clean(t)) > 1))[:MOST_EACH]


def from_words(task: str, searches: Sequence[str]) -> dict:
    """The targets that an instruction names, by the rules that read it anyway. Only from its sentences about the thing, never about the person."""
    told = f"{research.impersonal(task)} {' '.join(searches)}"
    roles = [m[0] for x in research._ROLES if (m := re.search(rf"\b(?:{x})\b", told, re.I))]
    where = places.asked(told)
    skip = {*offline.terms(" ".join(roles)), *(w for n in where for w in offline.terms(n)), *research._ALWAYS, "engineer", "engineering", "co", "founder", "cofounder"}
    return {"roles": cleaned(roles), "fields": cleaned([w for w in dict.fromkeys(offline.terms(" ".join(searches))) if w not in skip])[:8], "places": [where[0]] if where else [], "likes": []}


_COLUMNS = "version, targets, must_haves, dealbreakers, weights, source, why, created_at"


class Profiles:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Profiles:
        return cls(app.state.store.pool)

    async def _rows(self, sql: str, params: Sequence = ()) -> list[Profile]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            rows = await (await conn.execute(sql, params)).fetchall()
            await conn.commit()
        return [Profile(**{**r, "must_haves": tuple(r["must_haves"]), "dealbreakers": tuple(r["dealbreakers"])}) for r in rows]

    async def now(self) -> Profile | None:
        return next(iter(await self._rows(f"SELECT {_COLUMNS} FROM career_profile ORDER BY version DESC LIMIT 1")), None)

    async def all(self, limit: int = 50) -> list[Profile]:
        return await self._rows(f"SELECT {_COLUMNS} FROM career_profile ORDER BY version DESC LIMIT %s", (limit,))

    async def version(self, version: int) -> Profile | None:
        return next(iter(await self._rows(f"SELECT {_COLUMNS} FROM career_profile WHERE version = %s", (version,))), None)

    async def add(self, p: Profile) -> Profile | None:
        """The version after `p.version`, which has to be the newest still. None: somebody else changed it meanwhile, and nothing was written."""
        made = await self._rows(f"INSERT INTO career_profile (version, tenant, targets, must_haves, dealbreakers, weights, source, why) SELECT %s, %s, %s, %s, %s, %s, %s, %s"
                                f" WHERE %s = (SELECT coalesce(max(version), 0) FROM career_profile) ON CONFLICT (version) DO NOTHING RETURNING {_COLUMNS}",
                                (p.version + 1, tenancy.current_tenant(), Jsonb(p.targets), list(p.must_haves), list(p.dealbreakers), Jsonb(bounded(p.weights)), p.source, p.why, p.version))
        return made[0] if made else None

    async def first(self, task: str, searches: Sequence[str]) -> Profile:
        """The newest, or version 1 when there is none yet."""
        if (known := await self.now()) is not None:
            return known
        made = await self.add(Profile(0, from_words(task, searches), source=BEGUN, why="From what your routine asks for."))
        return made or await self.now()

    async def change(self, name: str, term: str, *, add: bool, source: str = SAID, why: str = "") -> Profile | None:
        """`name`: one of LISTS; to take a word out it does not matter which. A word that is ruled out is liked no more, and the other way round."""
        p, term = await self.now() or Profile(0), clean(term)
        if add and name not in LISTS or not term:
            raise ValueError("no such list, or no word")
        lists = {n: [x for x in p.of(n) if x != term] for n in LISTS}
        if add:
            lists[name] = cleaned([*lists[name], term])
        return await self.add(replace(p, targets={**p.targets, "likes": lists["likes"]}, must_haves=tuple(lists["must_haves"]), dealbreakers=tuple(lists["dealbreakers"]), source=source, why=why))

    async def edit(self, base: int, targets: Mapping, must_haves: Sequence[str], dealbreakers: Sequence[str], weights: Mapping[str, float]) -> Profile | None:
        return await self.add(Profile(base, {k: cleaned(targets.get(k, [])) for k in ("roles", "fields", "places", "likes")}, tuple(cleaned(must_haves)), tuple(cleaned(dealbreakers)), dict(weights), EDITED, "You changed it."))

    async def back_to(self, version: int) -> Profile | None:
        """That version again, as the newest. The ones in between stay."""
        then, now = await self.version(version), await self.now()
        if then is None or now is None:
            return None
        return await self.add(replace(then, version=now.version, source=ROLLED_BACK, why=f"You went back to version {version}."))


def bounded(weights: Mapping[str, float]) -> dict[str, float]:
    return {k: round(min(MOST, max(LEAST, float(v))), 2) for k, v in weights.items() if k in USUAL}


async def career_facts(app, most: int = 6) -> str:
    """What the person told Vox about their work, a few lines, for a model on this machine. Read each time and kept nowhere else, so that what is
    forgotten there is forgotten here."""
    from app.local.memory_store import profile as shared  # lazy: only its reading

    try:
        stated = await shared.stated(app)
    except Exception as exc:  # noqa: BLE001 - without them, then
        research.log.info("scout: the shared profile was not read error=%s", type(exc).__name__)
        return ""
    return "\n".join([line for x in stated if (line := " ".join(x.split())) and len(line) <= 200 and _WORK.search(line)][:most])
