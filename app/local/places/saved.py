"""The places a person gave a name: home, work, and favourites (Account, "Home and favourite places").

    SavedPlaces.for_app(app)    all(), save(...), remove(...)
    meant(places, words)        those that words like "home", "the office", "my gym" or "the salon" mean: by its name, else by what it is for
    point_of(app, place)        where it lies. Asked of Google once and held in memory only: of what Google says, only the id may be kept

An address is personal. It goes to Google when a way, the weather or something near it is asked for, and nowhere else: not to a model, a
search of the web or a log. A model is told the names of the places and nothing more (`names`).
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from app.local import tenancy

HOME, WORK, FAVOURITE = "home", "work", "favourite"
MOST = 30
NAMED = {HOME: "Home", WORK: "Work"}
OTHER = "other"
# What a favourite is for, and how somebody says it who does not say its name.
CATEGORIES = {
    "salon": r"salon|hair ?(?:salon|dresser|dresser's)|barber(?:'s| ?shop)?|spa|nail salon", "doctor": r"doctor(?:'s)?(?: office)?|clinic|dentist(?:'s)?|physio(?:therapist)?|hospital",
    "gym": r"gym|fitness (?:club|studio)|pool", "school": r"school|daycare|day care|college|university", "shopping": r"(?:grocery |super)?(?:market|store|shop)|mall|grocery",
    "food": r"restaurant|cafe|coffee shop|bar", "family": r"parents(?:'(?: house| place)?)?|family", "work_travel": r"work trip|client(?:'s)?(?: office| site)?|business trip",
    "vacation": r"vacation(?: home| place)?|holiday (?:home|place)|cottage|resort", OTHER: r"(?!)"}
_WORDS = {HOME: r"home|(?:my |the )?(?:house|flat|apartment|place)|my home(?: address)?|home address", WORK: r"(?:my |the )?(?:work|office|workplace|job)(?: address)?"}


class PlaceRefused(Exception):
    """`code`: label_taken, too_many."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class SavedPlace:
    id: str
    kind: str
    label: str
    address: str
    place_id: str | None = None
    category: str = OTHER

    @property
    def said(self) -> str:
        """As it is called to the person."""
        return {HOME: "your home address", WORK: "your work"}.get(self.kind, self.label)

    def waypoint(self) -> dict:
        return {"placeId": self.place_id} if self.place_id else {"address": self.address}


class SavedPlaces:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> SavedPlaces:
        return cls(app.state.store.pool)

    async def all(self) -> list[SavedPlace]:
        async with self._pool.connection() as conn:
            rows = await (await conn.execute("SELECT id::text, kind, label, address, place_id, category FROM saved_places"
                                             " ORDER BY array_position(ARRAY['home', 'work', 'favourite'], kind), lower(label)")).fetchall()
        return [SavedPlace(*row) for row in rows]

    async def save(self, *, kind: str, label: str, address: str, place_id: str | None, place: str | None = None, category: str = OTHER) -> SavedPlace:
        """A new one, or a change to `place`. Home and work are there once: saving one again changes it."""
        label = NAMED.get(kind) or " ".join(label.split())
        now = await self.all()
        there = next((p for p in now if p.id == place), None) if place else next((p for p in now if p.kind == kind and kind != FAVOURITE), None)
        if any(p.label.casefold() == label.casefold() and (there is None or p.id != there.id) for p in now):
            raise PlaceRefused("label_taken")
        if there is None and len(now) >= MOST:
            raise PlaceRefused("too_many")
        made = SavedPlace(there.id if there else str(uuid.uuid4()), kind, label, " ".join(address.split()), place_id, category if kind == FAVOURITE and category in CATEGORIES else OTHER)
        async with self._pool.connection() as conn:
            await conn.execute("INSERT INTO saved_places (id, kind, label, address, place_id, category) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE"
                               " SET kind = excluded.kind, label = excluded.label, address = excluded.address, place_id = excluded.place_id, category = excluded.category, updated_at = now()",
                               (made.id, made.kind, made.label, made.address, made.place_id, made.category))
            await conn.commit()
        return made

    async def remove(self, place: str) -> bool:
        async with self._pool.connection() as conn:
            done = await conn.execute("DELETE FROM saved_places WHERE id::text = %s", (place,))
            await conn.commit()
        return done.rowcount == 1


async def home(app) -> SavedPlace | None:
    return next((p for p in await SavedPlaces.for_app(app).all() if p.kind == HOME), None)


def meant(places: Sequence[SavedPlace], words: str) -> list[SavedPlace]:
    """One, when the words are a name. Of those that are only named by what they are for there can be several: then the person is asked."""
    said = " ".join(words.replace("’", "'").split()).strip(" .,?!").casefold()
    for p in places:
        if said == p.label.casefold() or re.fullmatch(rf"(?:my |the )?{re.escape(p.label.casefold())}", said) or p.kind in _WORDS and re.fullmatch(_WORDS[p.kind], said):
            return [p]
    bare = re.sub(r"^(?:my |the )", "", said)
    return [p for p in places if p.kind == FAVOURITE and re.fullmatch(CATEGORIES.get(p.category, r"(?!)"), bare)]


_POINTS: dict[tuple[str | None, str], tuple[float, float]] = {}


async def point_of(app, place: SavedPlace) -> tuple[float, float] | None:
    key = (tenancy.current_tenant(), place.place_id or place.address)
    if key not in _POINTS:
        from app.local.places import maps  # lazy: it reads this module

        _out, _spots, _about, found = await maps.look(app, place.address, None, 5_000)
        at = next((p.get("location") for p in found.get("places") or [] if isinstance(p, dict) and place.place_id in (None, p.get("id"))), None)
        if not isinstance(at, dict) or "latitude" not in at or "longitude" not in at:
            return None
        _POINTS[key] = (at["latitude"], at["longitude"])
    return _POINTS[key]


async def names(app) -> str:
    """For a model: which places have a name. Never where they are."""
    found = [p.label for p in await SavedPlaces.for_app(app).all()]
    return f"They saved these places by name: {', '.join(found)}. You do not have the addresses; the engine answers questions about them." if found else ""
