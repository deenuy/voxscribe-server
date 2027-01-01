"""Films and series from TMDB (https://developer.themoviedb.org), with the operator's own key.

What leaves the device: a country code, two dates, and the number of a title. Nothing about the person. TMDB asks that an
application says where its data is from: `SOURCE` stands beside the list. The key is read from the settings and never logged.

One question for each country and kind, then one for each title: its dates and its services differ by country, and both
are in the title's own answer for every country at once.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date

import httpx

from app.local.egress import gate as way_out
from app.local.feeds.items import Item, Prefs

log = logging.getLogger(__name__)

BASE = "https://api.themoviedb.org/3"
SOURCE = "TMDB"
TIMEOUT_S = 6.0
MOST_A_COUNTRY = 12     # titles looked at for one country and kind
AT_ONCE = 4
TRANSPORT = None        # a test's stand-in
THEATRICAL, DIGITAL = (2, 3), (4,)      # TMDB's release types: limited and wide in cinemas; digital


class Failed(Exception):
    """`code` says why, without a word of the answer."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _auth(key: str) -> tuple[dict, dict]:
    """A short key goes with the question, a long one (TMDB's read token) in a header."""
    return ({"api_key": key}, {}) if len(key) <= 40 else ({}, {"Authorization": f"Bearer {key}"})


async def _get(client: httpx.AsyncClient, key: str, path: str, **params) -> dict:
    query, headers = _auth(key)
    try:
        r = await client.get(f"{BASE}{path}", params={**params, **query}, headers=headers)
    except httpx.HTTPError as exc:
        raise Failed(f"unreachable_{type(exc).__name__}"[:50]) from None       # the text can carry the address with the key
    if r.status_code in (401, 403):
        raise Failed("key_refused")
    if r.status_code != 200:
        raise Failed(f"status_{r.status_code}")
    return r.json()


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def _services(detail: dict, region: str) -> tuple[str, ...]:
    found = ((detail.get("watch/providers") or {}).get("results") or {}).get(region) or {}
    names = [p.get("provider_name") or "" for p in found.get("flatrate") or []]
    return tuple(dict.fromkeys(n for n in names if n))[:6]


def _film_day(detail: dict, region: str, types: tuple[int, ...]) -> date | None:
    for country in (detail.get("release_dates") or {}).get("results") or []:
        if country.get("iso_3166_1") == region:
            days = sorted(d for d in (_day(x.get("release_date")) for x in country.get("release_dates") or [] if x.get("type") in types) if d)
            return days[0] if days else None
    return None


async def fetch(key: str, prefs: Prefs, first: date, last: date) -> list[Item]:
    """The titles of these days for each of the person's countries. Raises Failed."""
    span = {"gte": first.isoformat(), "lte": last.isoformat()}
    wanted: dict[tuple[str, int], set[tuple[str, str]]] = {}     # (movie|tv, number) -> {(country, kind)}
    async with way_out.client(way_out.FILMS, secrets=(key,), timeout=TIMEOUT_S, transport=TRANSPORT) as client:
        for region in prefs.regions:
            asked = (
                ("movie", "theatrical", {"region": region, "with_release_type": "2|3", "release_date.gte": span["gte"], "release_date.lte": span["lte"]}),
                ("movie", "digital", {"region": region, "watch_region": region, "with_release_type": "4", "with_watch_monetization_types": "flatrate",
                                      "release_date.gte": span["gte"], "release_date.lte": span["lte"]}),
                ("tv", "tv", {"watch_region": region, "with_watch_monetization_types": "flatrate", "first_air_date.gte": span["gte"], "first_air_date.lte": span["lte"]}),
            )
            for what, kind, params in asked:
                page = await _get(client, key, f"/discover/{what}", sort_by="popularity.desc", include_adult="false", **params)
                for row in (page.get("results") or [])[:MOST_A_COUNTRY]:
                    if isinstance(row.get("id"), int):
                        wanted.setdefault((what, row["id"]), set()).add((region, kind))

        gate = asyncio.Semaphore(AT_ONCE)

        async def one(what: str, number: int) -> dict | None:
            async with gate:
                try:
                    return await _get(client, key, f"/{what}/{number}", append_to_response="release_dates,watch/providers" if what == "movie" else "watch/providers")
                except Failed:
                    return None         # one title less, and the rest is kept

        details = await asyncio.gather(*(one(what, number) for what, number in wanted))
    items: list[Item] = []
    for (what, number), detail in zip(wanted, details, strict=True):
        if not detail or not (title := " ".join(str(detail.get("title") or detail.get("name") or "").split())):
            continue
        genres = tuple(g.get("name", "").lower() for g in detail.get("genres") or [] if g.get("name"))[:4]
        votes, rating = detail.get("vote_count") or 0, detail.get("vote_average")
        for region, kind in sorted(wanted[(what, number)]):
            if what == "movie":
                day = _film_day(detail, region, THEATRICAL if kind == "theatrical" else DIGITAL)
            else:
                day = _day(detail.get("first_air_date"))
            if day is None or not first <= day <= last:
                continue                # the country's own day is outside these days, or TMDB does not state it
            items.append(Item(
                item_id=f"tmdb:{what}:{number}", title=title, kind=kind, region=region, release_date=day,
                language=str(detail.get("original_language") or ""), genres=genres,
                providers=() if kind == "theatrical" else _services(detail, region),
                rating=round(float(rating), 1) if isinstance(rating, int | float) and votes >= 20 else None,
                overview="", source_url=f"https://www.themoviedb.org/{what}/{number}"))
    log.info("feeds: tmdb titles=%d rows=%d countries=%d", len(wanted), len(items), len(prefs.regions))
    return items
