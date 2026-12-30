"""What the rest of the engine asks of the moods.

A spoken turn asks nothing of the database: what holds is read once when a conversation begins (`told`), kept per person,
and each turn is looked at by rule (`turn`). A change the person makes is written beside the turn and kept here at once.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime

from app.local import assembled, events, tenancy
from app.local.context import device_zone, zone
from app.local.moods import profiles as p
from app.local.moods import resolve as r
from app.local.moods.store import Moods
from app.local.personal_style import store as personal_style
from app.local.tools.network import product_mode

log = logging.getLogger(__name__)

CHANGED_EVENT = "mood.changed"
FRESH_S = 60.0              # a typed question reads the settings again after this
_START, _END = "YOUR MOOD NOW:", p.ALWAYS


@dataclass(frozen=True)
class Held:
    settings: r.Settings
    moods: dict
    standing: r.Resolved
    name: str
    made: float

    def mood(self, resolved: r.Resolved | None = None) -> p.Mood | None:
        resolved = resolved or self.standing
        return self.moods.get(resolved.mood) if resolved.mood else None


_HELD: dict[str | None, Held] = {}


def on(app) -> bool:
    settings = getattr(getattr(app, "state", None), "settings", None)
    return bool(getattr(settings, "moods", False)) and product_mode(app) == "personal"


def local_now(app) -> tuple[datetime, datetime]:
    now = assembled.now_of(app)
    return now, now.astimezone(zone(device_zone(getattr(app.state, "settings", None))))


async def load(app, *, fresh: bool = False) -> Held | None:
    """What holds for this person now, read from the database unless it was read a moment ago. None with the switch off."""
    if not on(app):
        return None
    tenant = tenancy.current_tenant()
    held = _HELD.get(tenant)
    if held is not None and not fresh and time.monotonic() - held.made < FRESH_S:
        return held
    store = Moods.for_app(app)
    moods = await store.profiles()
    settings = await store.settings(set(moods))
    try:
        name = await personal_style.name_of(app)
    except Exception:  # noqa: BLE001 - without the name, then
        name = ""
    now, local = local_now(app)
    before = held.standing.mood if held is not None else None
    held = _HELD[tenant] = Held(settings, moods, r.standing(settings, now, local, set(moods)), name, time.monotonic())
    if before != held.standing.mood:
        _say_changed(held)
    return held


def held(app) -> Held | None:
    """As it was read last. No database."""
    return _HELD.get(tenancy.current_tenant()) if on(app) else None


def _say_changed(h: Held) -> None:
    mood = h.mood()
    try:
        events.publish(CHANGED_EVENT, {"mood": h.standing.mood or "", "source": h.standing.source,
                                       "motionScale": mood.avatar["motion_scale"] if mood else 1.0})
    except Exception as exc:  # noqa: BLE001 - a window that shows the mood reads it again
        log.info("moods: the change was not said (%s)", type(exc).__name__)


def _block(h: Held, resolved: r.Resolved | None = None) -> str:
    mood = h.mood(resolved)
    return p.block(mood, name=h.name, level=h.settings.charm_level) if mood is not None else ""


async def told(app, *, voice: bool = False) -> str:
    """The lines for a conversation that begins now, for the reply model and for an answer on the screen. Empty with no mood."""
    try:
        h = await load(app, fresh=voice)       # a spoken conversation begins: the timetable is looked at now, and holds until it ends
        return _block(h) if h is not None else ""
    except Exception as exc:  # noqa: BLE001 - how something is said is no reason not to say it
        log.warning("moods: it could not be read error=%s", type(exc).__name__)
        return ""


def restyled(style: str, block: str) -> str:
    """A session's style with this block where its mood block stood, or at its end."""
    start = style.find(_START)
    if start == -1:
        return f"{style}\n\n{block}".strip() if block else style
    end = style.find(_END, start)
    end = len(style) if end == -1 else end + len(_END)
    return (style[:start] + block + style[end:]).strip()


def turn(app, style: str, text: str) -> tuple[str | None, str, r.Resolved | None]:
    """(the session's style with the mood of this turn, or None when it is as it stands; the note for this turn; what holds).
    By rule and from what is held: no database, no model."""
    h = held(app)
    if h is None:
        return None, "", None
    now = r.for_turn(h.standing, text)
    block = _block(h, now)
    has = style.find(_START)
    same = (has == -1 and not block) or (has != -1 and block and style.find(block) != -1)
    return (None if same else restyled(style, block)), now.note, now


def speed(app, base: float) -> float:
    """The voice's speed in the mood that holds. A voice that takes no speed ignores it."""
    h = held(app)
    mood = h.mood() if h is not None else None
    return base if mood is None else round(min(1.5, max(0.7, base * float(mood.voice.get("rate", 1.0)))), 3)


# ── a change the person makes ────────────────────────────────────────────────

async def choose(app, to: str | None, by: str) -> Held | None:
    """A mood by hand until its block ends or two hours passed, or None for the timetable again."""
    h = await load(app, fresh=True)
    if h is None or (to is not None and to not in h.moods) or (to == p.CHARM and not h.settings.charm):
        return None
    now, local = local_now(app)
    store = Moods.for_app(app)
    until = None if to is None else min(now + r.OVERRIDE_MOST, r.block_end(h.settings, local).astimezone(now.tzinfo)) if h.settings.auto else now + r.OVERRIDE_MOST
    await store.set(override_mood=to, override_until=until, **({"discreet": False} if to is None else {}))
    await store.changed(local, h.standing.mood or "", to or "auto", by)
    log.info("moods: chosen to=%s by=%s", to or "auto", by)
    return await load(app, fresh=True)


async def _apply(app, ask: str, by: str) -> None:
    h = await load(app, fresh=True)
    if h is None:
        return
    store, (_now, local) = Moods.for_app(app), local_now(app)
    if ask == "auto":
        await choose(app, None, by)
    elif ask == "discreet":
        await store.set(discreet=True)
        await store.changed(local, h.standing.mood or "", "discreet", by)
    elif ask == "less":
        if h.standing.mood == p.CHARM and h.settings.charm_level != p.LEVELS[0]:
            await store.set(charm_level=p.LEVELS[p.LEVELS.index(h.settings.charm_level) - 1])
            await store.changed(local, p.CHARM, "less", by)
        else:
            await choose(app, p.STEADY, by)
    elif ask == "no_flirt":
        await choose(app, p.UNWIND, by)
    elif ask == "playful":
        await choose(app, "recharge", by)          # never the one mood that is theirs to allow: that is chosen on the screen
    else:
        await choose(app, ask, by)
    await load(app, fresh=True)


async def said(app, text: str, by: str = "voice") -> str | None:
    """The person changes the mood with their words ("work mode", "back to auto"): Vox's answer, or None when the words are something else.
    What they asked holds from the next sentence on."""
    if not on(app) or (ask := r.asked(text)) is None:
        return None
    try:
        await _apply(app, ask, by)
    except Exception as exc:  # noqa: BLE001 - said as not done, and never as done
        log.warning("moods: the change was not kept error=%s", type(exc).__name__)
        return "I couldn't change that just now."
    return r.SAID[ask]


async def typed(app, text: str) -> list[str] | None:
    line = await said(app, text, "typed")
    return None if line is None else [line]


# ── for a check-in ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ForCheckin:
    mood: str = ""
    source: str = ""
    persona: str = ""
    styles: tuple[str, ...] = ()
    enabled: bool = True
    every: float = 1.0
    aloud: bool = True


async def for_checkin(app) -> ForCheckin:
    """How a check-in is written in the mood that holds. The mood that is the person's to allow never writes one: its hours use Unwind's
    manner, and a check-in is said aloud in them only when the person allowed that."""
    try:
        h = await load(app)
    except Exception:  # noqa: BLE001 - then as without moods
        h = None
    mood = h.mood() if h is not None else None
    if mood is None:
        return ForCheckin()
    aloud = True
    if mood.id == p.CHARM:
        aloud, mood = h.settings.charm_aloud, h.moods.get(p.UNWIND, mood)
    if h.settings.discreet:
        aloud = False
    return ForCheckin(h.standing.mood or "", h.standing.source, f"{mood.persona} Sound {', '.join(mood.keywords[:5])}.", tuple(mood.checkin.get("styles") or ()),
                      bool(mood.checkin.get("enabled", True)), float(mood.checkin.get("every", 1.0)), aloud)


def forget(app) -> None:
    """What is held is read again by whoever asks next."""
    _HELD.pop(tenancy.current_tenant(), None)

