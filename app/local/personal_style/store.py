"""The one row of personal_style (migration 054), in the tenant's scope. No word of it goes to a log, an event or a trace.

The avatar stands in the same row and is no part of `Style`: a save of the texts and choices does not touch it, and neither does removing them."""
from __future__ import annotations

import logging
from dataclasses import asdict, fields

from psycopg.rows import dict_row

from app.local import events
from app.local.people import People
from app.local.personal_style import warmth, words
from app.local.personal_style.words import Style
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.personal_style")
_COLUMNS = tuple(f.name for f in fields(Style))
CLASSIC = "classic"


class Styles:
    def __init__(self, pool) -> None:
        self._pool = pool

    @classmethod
    def for_app(cls, app) -> Styles:
        return cls(app.state.store.pool)

    async def read(self) -> Style:
        async with self._pool.connection() as conn:
            conn.row_factory = dict_row
            row = await (await conn.execute(f"SELECT {', '.join(_COLUMNS)} FROM personal_style")).fetchone()
        return Style(**row) if row else Style()

    async def save(self, s: Style) -> Style:
        values = asdict(s)
        async with self._pool.connection() as conn:
            await conn.execute(f"INSERT INTO personal_style ({', '.join(_COLUMNS)}) VALUES ({', '.join(f'%({c})s' for c in _COLUMNS)})"
                               f" ON CONFLICT (only_row) DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in _COLUMNS)}, updated_at = now()", values)
            await conn.commit()
        return s

    async def clear(self) -> None:
        async with self._pool.connection() as conn:
            avatar = await (await conn.execute("DELETE FROM personal_style RETURNING avatar")).fetchone()
            if avatar and avatar[0] != CLASSIC:
                await conn.execute("INSERT INTO personal_style (avatar) VALUES (%s)", avatar)
            await conn.commit()

    async def avatar(self) -> str:
        async with self._pool.connection() as conn:
            row = await (await conn.execute("SELECT avatar FROM personal_style")).fetchone()
        return row[0] if row else CLASSIC

    async def wear(self, avatar: str) -> str:
        async with self._pool.connection() as conn:
            await conn.execute("INSERT INTO personal_style (avatar) VALUES (%s) ON CONFLICT (only_row) DO UPDATE SET avatar = excluded.avatar, updated_at = now()", (avatar,))
            await conn.commit()
        events.publish("avatar.changed", {"avatar": avatar})
        return avatar


def switched_on(app) -> bool:
    """The engine's switch for the opener and the closer (VOXSCRIBE_WARMTH), in the personal product only."""
    return bool(getattr(app.state.settings, "warmth", False)) and product_mode(app) == "personal"


def avatars_on(app) -> bool:
    """The engine's switch for the choice of an avatar (VOXSCRIBE_AVATARS), in the personal product only."""
    return bool(getattr(app.state.settings, "avatars", False)) and product_mode(app) == "personal"


def greets(app, s: Style) -> bool:
    """Whether the person chose a greeting and the engine has it on. Then the name comes from the templates alone, not from the instructions."""
    return s.greetings != "off" and switched_on(app)


async def name_of(app) -> str:
    """What to call the person: the given name of the profile, else the first word of the name."""
    p = await People.for_app(app).read()
    return ((p.given_name or "").strip() or (p.display_name or "").strip().split(" ")[0]) if p else ""


async def told(app, *, voice: bool = False, sources: bool = False, draft: Style | None = None) -> str:
    """The words for a step that writes to the person. Empty when nothing was chosen, in another product, and when it cannot be read: how something is said is no reason not to say it."""
    try:
        if product_mode(app) != "personal":
            return ""
        s = draft if draft is not None else await Styles.for_app(app).read()
        if sources:
            return words.for_sources(s)
        name = "" if greets(app, s) else await name_of(app)
        return (words.for_voice if voice else words.for_text)(s, name) if s.chosen else ""
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("personal style: it could not be read error=%s", type(exc).__name__)
        return ""


async def spoken(app, *, late: bool = False) -> str | None:
    """For the close of a spoken answer, or with `late` the line before one that is slow (VOX-PSN-008): None when none is said, else the name to say
    ("" for none). Only with the engine's switch on and in the personal product. A close needs the greeting Warm, a late line any greeting and "speak while working"."""
    try:
        if not switched_on(app):
            return None
        s = await Styles.for_app(app).read()
        if s.greetings == "off" or not s.speak_while_working if late else s.greetings != "warm":
            return None
        return (warmth.clean_name(s.preferred_name) or warmth.clean_name(await name_of(app))) if s.use_name else ""
    except Exception as exc:  # noqa: BLE001 - an answer stands without its close
        log.warning("personal style: the spoken lines could not be read error=%s", type(exc).__name__)
        return None
