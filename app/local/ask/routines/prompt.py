"""The spoken word that a routine has something new, and the answer to it (VOX-GOL-005).

    Prompter      one of the due scheduler's keepers. On each pass: is there a result that nobody opened and that was not said yet?
                  May Vox speak now (the gate of the check-ins: the person's hours, no quiet day, nothing in the calendar, nobody speaking)?
                  Then a voice client is asked (event `notification.line`). It fetches the line once and listens for an answer
    the line      "Morning, Sam. Your job roundup is in, five new roles. Want to look?"
    the answer    yes: the app opens the result (event `routine.open`). "read them": the first three are said. "later": it stays unread

Asked once: when the line was fetched it is not said again. A client that did not fetch it is asked again a quarter of an hour later,
three times in all. Nothing here holds a word of the person in a log or an event: identifiers, counts and codes.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial

from app.local import assembled, events, tenancy
from app.local.ask.routines import research, service, spoken
from app.local.ask.routines import store as s
from app.local.checkins import schedule as checkins
from app.local.checkins.store import Checkins
from app.local.context import device_zone, zone
from app.local.voice import replying

log = logging.getLogger("app.local.ask.routines.prompt")

LINE_EVENT, OPEN_EVENT = "notification.line", "routine.open"
ROUTE = "routine"
AGAIN = timedelta(minutes=15)
NOT_NOW = timedelta(minutes=5)          # after the gate said no, before it is asked again
MOST_ASKS = 3
FETCH = timedelta(minutes=1)            # for a voice client to fetch the line
ANSWER = timedelta(minutes=2)
SILENCE_S = 4.0                         # nobody spoke for this long, before a result that was asked for is announced


@dataclass(frozen=True)
class _Asked:
    tenant: str | None
    routine: str
    number: int
    line: str
    at: datetime


def _held(app, name: str) -> dict:
    found = getattr(app.state, name, None)
    if found is None:
        found = {}
        setattr(app.state, name, found)
    return found


def _now(app) -> datetime:
    return service.now_of(app)


def line_of(name: str, title: str, shown: int, delivery: dict, local: datetime, owner: str | None = None) -> str:
    """The one sentence, from the hour, the name Vox calls the person, the routine's name and a count. Nothing of what was found. `owner`: the
    agent that did the work, which is then named for it."""
    hello = "Morning" if local.hour < 12 else "Afternoon" if local.hour < 18 else "Evening"
    if owner:
        return f"{hello}{f', {name}' if name else ''}. {spoken.clean(owner)} found {spoken.counted(shown, str(delivery.get('item_word') or ''))}. Want to look?"
    called = str(delivery.get("spoken_name") or "").strip() or title
    return f"{hello}{f', {name}' if name else ''}. Your {called} is in, {spoken.counted(shown, str(delivery.get('item_word') or ''))}. Want to look?"


class Prompter:
    def __init__(self, app) -> None:
        self._app = app

    async def next_at(self) -> datetime | None:
        return None                     # each pass asks, and there is one a minute

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if not research.on(self._app):
            return None
        now = _now(self._app)
        if (wait := _held(self._app, "routine_not_before").get(tenancy.current_tenant())) is not None and now < wait:
            return None
        waits = [x for x in await s.Store.for_app(self._app).to_prompt(now - research.SHOWN_FOR)
                 if x["prompt_tries"] < MOST_ASKS and (x["prompt_asked_at"] is None or now - x["prompt_asked_at"] >= AGAIN)]
        return partial(self._ask, waits[0]) if waits and events.somebody_listens() else None

    async def _ask(self, x: dict) -> None:
        app, now = self._app, _now(self._app)
        book = Checkins.for_app(app)
        # A time that the person asked to hear about is said as soon as nobody speaks. Any other waits for the gate of the check-ins:
        # the person's hours, no quiet day, nothing in the calendar, and nobody who talked to Vox a moment ago.
        why = (None if await replying.quiet(app, for_s=SILENCE_S, at_most_s=0) else "speaking") if x["announce"] else await checkins.blocked_by(app, book, await book.settings(), now)
        if why is not None:
            _held(app, "routine_not_before")[tenancy.current_tenant()] = now + NOT_NOW
            log.info("routine: not said now reason=%s", why)
            return
        try:
            name = (await assembled.parts(app)).get("name", "")
        except Exception:  # noqa: BLE001 - without the name, then
            name = ""
        local = now.astimezone(zone(device_zone(getattr(app.state, "settings", None))))
        asked, ident = _held(app, "routine_lines"), str(uuid.uuid4())
        for old in [k for k, v in asked.items() if now - v.at > FETCH]:
            del asked[old]
        asked[ident] = _Asked(tenancy.current_tenant(), x["routine"], x["number"], line_of(name, x["title"], x["shown"], x["delivery"], local, x["owner"]), now)
        await s.Store.for_app(app).note(x["routine"], x["number"], prompt_asked_at=now, prompt_tries=x["prompt_tries"] + 1)
        events.publish(LINE_EVENT, {"notificationId": ident})
        log.info("routine: a voice client was asked id=%s number=%d try=%d", x["routine"], x["number"], x["prompt_tries"] + 1)


async def fetch(app, ident: str) -> str | None:
    """The line for the voice client that may speak now, once. From here on it counts as said, and an answer is listened for."""
    asked = _held(app, "routine_lines").pop(ident, None)
    if asked is None or asked.tenant != tenancy.current_tenant() or _now(app) - asked.at > FETCH:
        return None
    await s.Store.for_app(app).note(asked.routine, asked.number, prompted_at=_now(app))
    _held(app, "routine_asked")[asked.tenant] = _Asked(asked.tenant, asked.routine, asked.number, "", _now(app))
    return asked.line
