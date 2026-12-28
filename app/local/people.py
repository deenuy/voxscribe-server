"""The person this data belongs to (VOX-PLT-017, migration 037): their name, where they live and their picture.

    People.for_app(app).read()            the profile, or None when nobody has written one
    People.for_app(app).write(**changes)  change some of it; the first time it needs a name
    People.for_app(app).set_picture(...)  a PNG, JPEG or WebP of at most 2 MB; None removes it
    history(app)                          how much is kept for them, as counts

The caller is in the tenant's scope, so with sign-in each person has a row of their own schema, and without it the owner
of the machine has the one of the shared schema. scripts/adopt_history.py takes that row, with everything else, into the
schema of the account they sign in with. Logs carry no name, place or address.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import available_timezones

from psycopg import sql

from app.local import tenancy

MAX_PICTURE_BYTES = 2 * 1024 * 1024
FIELDS = ("display_name", "given_name", "family_name", "email", "town", "region", "country", "time_zone")
_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))


class ProfileRefused(Exception):
    """A value that is not kept. `code` names the rule; the value is not in it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Person:
    id: str
    subject: str | None
    provider: str
    display_name: str
    given_name: str | None
    family_name: str | None
    email: str | None
    town: str | None
    region: str | None
    country: str | None
    time_zone: str | None
    picture_type: str | None
    picture_digest: str | None          # changes with the picture
    created_at: datetime
    updated_at: datetime

    @property
    def initials(self) -> str:
        """For the place of a picture: the first letters of the first and the last word of the name."""
        words = [w for w in self.display_name.split() if w[0].isalnum()]
        return "".join(w[0] for w in ([words[0], words[-1]] if len(words) > 1 else words[:1])).upper() or "?"

    @property
    def called(self) -> str:
        """What they are called when spoken to: the given name, else the first word of the name that is no title."""
        return self.given_name or next((w for w in self.display_name.split() if not w.endswith(".")), self.display_name)

    @property
    def lives_in(self) -> str | None:
        """The town as a weather question names it."""
        return ", ".join(p for p in (self.town, self.region or self.country) if p) if self.town else None


_COLUMNS = ("id::text, subject, provider, display_name, given_name, family_name, email, town, region, country, time_zone,"
            " picture_type, md5(picture), created_at, updated_at")


def picture_type(data: bytes) -> str:
    if not data or len(data) > MAX_PICTURE_BYTES:
        raise ProfileRefused("picture_size")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    for magic, kind in _MAGIC:
        if data.startswith(magic):
            return kind
    raise ProfileRefused("picture_type")            # an SVG can hold a script, so what it says it is does not count


class People:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> People:
        return cls(app.state.store.pool)

    async def read(self) -> Person | None:
        async with self._pool.connection() as conn:
            row = await (await conn.execute(f"SELECT {_COLUMNS} FROM user_profile")).fetchone()
        return Person(*row) if row is not None else None

    async def write(self, *, subject: str | None = None, provider: str | None = None, **changes: str | None) -> Person:
        if set(changes) - set(FIELDS):
            raise ValueError("not a field of a profile")
        clean = {k: (" ".join(v.split()) or None) if isinstance(v, str) else None for k, v in changes.items()}
        if "display_name" in clean and clean["display_name"] is None:
            raise ProfileRefused("name_missing")
        if (zone := clean.get("time_zone")) is not None and zone not in available_timezones():
            raise ProfileRefused("time_zone")
        clean |= {k: v for k, v in (("subject", subject), ("provider", provider)) if v is not None}
        async with self._pool.connection() as conn, conn.transaction():
            there = await (await conn.execute("SELECT 1 FROM user_profile FOR UPDATE")).fetchone()
            if there is None:
                if clean.get("display_name") is None:
                    raise ProfileRefused("name_missing")
                clean |= {"id": str(uuid.uuid4()), "tenant": tenancy.current_tenant()}
                await conn.execute(sql.SQL("INSERT INTO user_profile ({}) VALUES ({})").format(
                    sql.SQL(", ").join(map(sql.Identifier, clean)), sql.SQL(", ").join(sql.Placeholder() * len(clean))),
                    tuple(clean.values()))
            elif clean:
                await conn.execute(sql.SQL("UPDATE user_profile SET {}, updated_at = now()").format(
                    sql.SQL(", ").join(sql.SQL("{} = {}").format(sql.Identifier(k), sql.Placeholder()) for k in clean)),
                    tuple(clean.values()))
            return Person(*await (await conn.execute(f"SELECT {_COLUMNS} FROM user_profile")).fetchone())

    async def picture(self) -> tuple[bytes, str] | None:
        async with self._pool.connection() as conn:
            row = await (await conn.execute("SELECT picture, picture_type FROM user_profile WHERE picture IS NOT NULL")).fetchone()
        return (bytes(row[0]), row[1]) if row is not None else None

    async def set_picture(self, data: bytes | None) -> bool:
        """False when there is no profile to put it on."""
        kind = picture_type(data) if data is not None else None
        async with self._pool.connection() as conn:
            done = await conn.execute("UPDATE user_profile SET picture = %s, picture_type = %s, updated_at = now()", (data, kind))
            await conn.commit()
        return done.rowcount == 1


# What is counted for the profile page, with the condition that leaves out what was deleted.
_HISTORY = {"conversations": "meetings WHERE origin = 'wake'", "recordings": "meetings WHERE origin IS DISTINCT FROM 'wake'",
            "memories": "memory_items WHERE deleted_at IS NULL AND state <> 'superseded'", "reminders": "reminders",
            "commitments": "commitments", "tasks": "agent_runs"}


async def history(app) -> dict[str, int]:
    async with app.state.store.pool.connection() as conn:
        counts = await (await conn.execute(
            "SELECT " + ", ".join(f"(SELECT count(*) FROM {source})" for source in _HISTORY.values()))).fetchone()
    return dict(zip(_HISTORY, counts, strict=True))


def etag(digest: str) -> str:
    return hashlib.sha256(digest.encode()).hexdigest()[:16]
