"""OpenStreetMap: where a town lies (Nominatim) and what is around it (Overpass).

Both are run by volunteers and ask for the same few things, which hold here: a name of the program with each request, one request at a
time, no more than one a second, answers kept (a town for good, places for a day), and "OpenStreetMap contributors" beside what is shown.
A service that says no is not asked again for that question: the web search answers it.

What leaves the device is the town, and then the middle of it with a distance and a kind of place. No name, no address, no question.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
from dataclasses import asdict, dataclass

import httpx

from app.local.egress import gate
from app.local.version import engine_version

log = logging.getLogger("app.local.places")

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = "https://overpass-api.de/api/interpreter"
CREDIT = "OpenStreetMap contributors"
KEPT_H = 24
APART_S = 1.1
TOWN_S, PLACES_S = 6.0, 20.0
MOST = 1000                     # the service cuts a longer list in no order, so that a near one could be missing; the nearest few are told
TRANSPORT: httpx.AsyncBaseTransport | None = None

_ONE = asyncio.Lock()
_last = 0.0


class Unavailable(Exception):
    """A service did not answer, or said no. `code` is fixed text."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Place:
    name: str
    km: float
    address: str = ""
    hours: str = ""


async def _ask(method: str, url: str, timeout_s: float, **more) -> object:
    global _last
    async with _ONE:
        await asyncio.sleep(max(0.0, _last + APART_S - time.monotonic()))
        try:
            async with gate.client(gate.MAP, timeout=timeout_s, transport=TRANSPORT, headers={"User-Agent": f"VoxScribe/{engine_version()}"}) as client:
                answer = await client.request(method, url, **more)
            if answer.status_code != 200:
                raise Unavailable(f"http_{answer.status_code}")
            return answer.json()
        except httpx.HTTPError as exc:
            raise Unavailable(type(exc).__name__) from None
        except ValueError:
            raise Unavailable("not_json") from None
        finally:
            _last = time.monotonic()


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def _line(value: object, most: int) -> str:
    """Text of strangers: one line, no control signs and none that write markup or a link."""
    return re.sub(r"[\x00-\x1f\x7f<>\[\]`*_|\\]+", " ", str(value or "")).strip()[:most]


def read(answer: object, lat: float, lon: float) -> list[Place]:
    """The named places of an answer, the nearest first. One that stands there twice is one."""
    found: dict[tuple[str, str], Place] = {}
    for e in answer.get("elements", []) if isinstance(answer, dict) else []:
        tags, at = e.get("tags") or {}, e.get("center") or e
        name = " ".join(_line(tags.get("name"), 80).split())
        if not name or not isinstance(at.get("lat"), int | float) or not isinstance(at.get("lon"), int | float):
            continue
        street = " ".join(_line(p, 60) for p in (tags.get("addr:housenumber"), tags.get("addr:street")) if p)
        address = ", ".join(p for p in (street, _line(tags.get("addr:city"), 60)) if p)
        place = Place(name, round(_km(lat, lon, at["lat"], at["lon"]), 1), address, " ".join(_line(tags.get("opening_hours"), 90).split()))
        key = (name.casefold(), street.casefold())
        if key not in found or place.km < found[key].km:
            found[key] = place
    return sorted(found.values(), key=lambda p: p.km)


class Osm:
    def __init__(self, pool) -> None:
        self._pool = pool

    async def _one(self, sql: str, params: tuple):
        async with self._pool.connection() as conn:
            cur = await conn.execute(sql, params)
            row = await cur.fetchone() if cur.description else None
            await conn.commit()
            return row

    async def town(self, name: str) -> tuple[float, float] | None:
        """The middle of a town. Asked once for each name."""
        key = " ".join(name.casefold().split())[:80]
        if (row := await self._one("SELECT lat, lon FROM place_points WHERE name = %s", (key,))) is not None:
            return row[0], row[1]
        answer = await _ask("GET", NOMINATIM, TOWN_S, params={"q": name[:80], "format": "jsonv2", "limit": 1})
        try:
            lat, lon = float(answer[0]["lat"]), float(answer[0]["lon"])
        except (IndexError, KeyError, TypeError, ValueError):
            return None
        await self._one("INSERT INTO place_points (name, lat, lon) VALUES (%s, %s, %s) ON CONFLICT (name) DO NOTHING", (key, lat, lon))
        return lat, lon

    async def around(self, kind: str, filters: tuple[str, ...], point: tuple[float, float], metres: int) -> list[Place]:
        """The places that one of `filters` fits, the nearest first. `filters` are ours, never the person's words."""
        lat, lon = point
        key = f"{kind}:{metres}:{lat:.3f}:{lon:.3f}"
        if (row := await self._one("SELECT found FROM place_cache WHERE key = %s AND asked_at > now() - make_interval(hours => %s)", (key, KEPT_H))) is not None:
            return [Place(**p) for p in row[0]]
        parts = "".join(f"nwr{f}(around:{metres},{lat:.5f},{lon:.5f});" for f in filters)
        answer = await _ask("POST", OVERPASS, PLACES_S, data={"data": f"[out:json][timeout:15];({parts});out center tags {MOST};"})
        found = [p for p in read(answer, lat, lon) if p.km * 1000 <= metres + 100]
        await self._one("INSERT INTO place_cache (key, found) VALUES (%s, %s::jsonb) ON CONFLICT (key) DO UPDATE SET found = EXCLUDED.found, asked_at = now()",
                        (key, json.dumps([asdict(p) for p in found])))
        await self._one("DELETE FROM place_cache WHERE asked_at < now() - interval '7 days'", ())
        return found
