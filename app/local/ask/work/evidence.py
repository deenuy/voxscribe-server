"""What is known, what is missing, and why something is looked up (VOX-WRK-012). Adapted from the owner's specification "Foundry", its evidence-driven
decision layer.

    requirements(rigor)                 what has to be proven, from checklists.yaml and never from a prompt
    gaps(needed, claims, ...)           which of that is missing, stale or incomplete, each with its reason. By code
    Memory                              what earlier work found and compared, kept with its source and used again while it is fresh

A claim: {type, text, refs, name, amount, when, as_of}. It is there only when the page it cites backed it (desk.py backed). A search is made for a gap and
for nothing else, at most `rounds` times; what is still missing then is told on the page and never hidden. Every decision is one line of the log, for the person.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import get_args

import yaml
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.local import tenancy
from app.local.ask.work.schema import ClaimType

PLAN, INVESTOR, SECTIONS, AUDIENCE, STARTUP = "plan", "investor", "sections", "audience", "startup"
TYPES = get_args(ClaimType)
_WORDS = ("market", "rivals", "rival", "numbers", "search", "other")
EACH = 3                    # rivals that are looked up by name, each on its own
_FIELDS = ("name", "amount", "when")
UNDATED_DAYS = 120


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Requirement(_Strict):
    id: str
    claim: str
    what: str
    belongs: str = ""
    least: int = Field(1, ge=1, le=6)
    fields: tuple[str, ...] = ()
    days: int = Field(365, ge=1, le=3650)
    searches: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _known(self) -> Requirement:
        if self.claim not in TYPES or not set(self.fields) <= set(_FIELDS):
            raise ValueError(f"{self.id}: an unknown kind of claim or field")
        for words in self.searches:
            words.format(**dict.fromkeys((*_WORDS, "year"), ""))
        return self


class Rigor(_Strict):
    needs: tuple[str, ...]
    bar: float = Field(ge=0, le=5)
    sums: bool


class Budget(_Strict):
    rounds: int = Field(ge=1, le=5)
    searches: int = Field(ge=1, le=60)
    second_looks: int = Field(ge=0, le=3)
    weak_below: float = Field(ge=1, le=5)
    never_below: int = Field(ge=1, le=5)


class Checklists(_Strict):
    version: str
    budget: Budget
    rigor: dict[str, Rigor]
    requirements: dict[str, tuple[Requirement, ...]]

    @model_validator(mode="after")
    def _whole(self) -> Checklists:
        if missing := {n for r in self.rigor.values() for n in r.needs} - set(self.requirements):
            raise ValueError(f"no requirements for {sorted(missing)}")
        return self


# A file that is wrong stops the start of the engine, and is not discovered in the middle of a work.
CHECKLISTS = Checklists(**yaml.safe_load((Path(__file__).parent / "checklists.yaml").read_text(encoding="utf-8")))

_INVESTOR = re.compile(r"\binvestors?\b|\bvalidat\w+|\bmarket (?:size|sizing)\b|\bfunding\b|\bTAM\b|\bdue diligence\b|\bnumbers? sourced\b|\bventure\b|\bfund(?:ed|raising)\b", re.I)


def rigor_of(request: str) -> str:
    """How much has to be proven, by the words of the request. Advice alone is an answer of Ask, and no work."""
    return INVESTOR if _INVESTOR.search(request) else PLAN


def requirements(rigor: str) -> list[Requirement]:
    return [r for need in CHECKLISTS.rigor[rigor].needs for r in CHECKLISTS.requirements[need]]


# ── what is missing ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Gap:
    need: Requirement
    reason: str


_MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def as_of(when: str, today: date) -> date | None:
    """The day that a date in words ends at the latest: "March 2026", "2026-03", "2025". None: it names no year, or one that has not come."""
    year = re.search(r"\b(20[0-4]\d)\b", when)
    if year is None:
        return None
    y, month = int(year[1]), re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", when, re.I)
    m = _MONTHS[month[1].lower()] if month else int(n[1]) if (n := re.search(r"20\d\d-(0[1-9]|1[0-2])", when)) else 12
    end = date(y, m, 28)
    return min(end, today) if y <= today.year else None


def fresh(claim: dict, need: Requirement, today: date) -> bool:
    """One without a date counts from the day it was read, and for a shorter time: nobody knows how old it was then."""
    return (today - date.fromisoformat(claim["as_of"])).days <= (need.days if claim.get("dated", True) else min(need.days, UNDATED_DAYS))


def satisfies(claim: dict, need: Requirement, sources: set[int]) -> bool:
    return claim["type"] == need.claim and all(claim.get(f) for f in need.fields) and bool(claim["refs"]) and set(claim["refs"]) <= sources


def gaps(needed: Sequence[Requirement], claims: Sequence[dict], sources: set[int], today: date) -> list[Gap]:
    """A claim counts when its kind, its fields and its sources are there and it is not too old."""
    out = []
    for need in needed:
        fits = [c for c in claims if satisfies(c, need, sources)]
        now = [c for c in fits if fresh(c, need, today)]
        if len(now) >= need.least:
            continue
        reason = f"{len(now)} of {need.least} found"
        if old := len(fits) - len(now):
            reason += f", {old} too old"
        if half := sum(c["type"] == need.claim for c in claims) - len(fits):
            reason += f", {half} without {' or '.join(need.fields)}" if need.fields else ""
        out.append(Gap(need, reason))
    return out


def searches(gap: Gap, subject: dict, round_: int, year: int) -> list[str]:
    """The words for this round. One that has no more words has been looked for enough."""
    if round_ >= len(gap.need.searches):
        return []
    words, rivals = gap.need.searches[round_], [r for r in subject.get("rivals") or () if r]
    said = {k: subject.get(k, "") for k in _WORDS} | {"rivals": ", ".join(rivals), "year": year}
    rows = [words.format(**said | {"rival": r}).split() for r in (rivals[:EACH] if "{rival}" in words else ("",))]
    return [" ".join(r) for r in rows if len(r) > 1]


# ── how the work goes on, day by day ─────────────────────────────────────────

_STAGES = (("Research", "Vox", (), 2), ("Choosing one", "you", ("Research",), 1), ("Requirements", "Vox", ("Choosing one",), 1), ("Reading them", "you", ("Requirements",), 1),
           ("Clickable screens", "Vox", ("Requirements",), 1), ("Building", "you", ("Reading them", "Clickable screens"), 7), ("Launch kit", "Vox", ("Reading them",), 1), ("Launch", "you", ("Building", "Launch kit"), 2))


def cadence() -> list[list[str]]:
    """[stage, whose it is, days]: each begins when what it waits for has ended."""
    ends, out = {}, []
    for name, who, after, days in _STAGES:
        begin = max((ends[a] for a in after), default=0)
        ends[name] = begin + days
        out.append([name, who, f"Day {begin + 1}" if days == 1 else f"Days {begin + 1} to {ends[name]}"])
    return out


# ── what earlier work found ──────────────────────────────────────────────────


def key(subject: str) -> str:
    return " ".join(re.findall(r"\w+", subject.casefold()))[:120]


class Memory:
    """The table `evidence` (migration 049), in the tenant's scope: facts of the web on a market, and nothing about the person."""

    def __init__(self, pool) -> None:
        self._pool = pool

    async def of(self, subject: str) -> list[dict]:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            return await (await conn.execute("SELECT type, text, fields, as_of::text, sources FROM evidence WHERE subject = %s ORDER BY as_of DESC LIMIT 60", (key(subject),))).fetchall()

    async def keep(self, subject: str, claims: Sequence[dict], sources: dict[int, dict]) -> None:
        async with self._pool.connection() as conn:
            for c in claims:
                await conn.execute("INSERT INTO evidence (tenant, subject, type, text, fields, as_of, sources) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (subject, type, text) DO UPDATE SET as_of = excluded.as_of, sources = excluded.sources",
                                   (tenancy.current_tenant(), key(subject), c["type"], c["text"], Jsonb({f: c.get(f, "") for f in _FIELDS} | {"dated": c.get("dated", True)}), c["as_of"],
                                    Jsonb([{k: sources[r][k] for k in ("title", "url", "site", "opened", "text")} for r in c["refs"] if r in sources])))
            await conn.commit()
