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
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial

from app.local import assembled, events, tenancy
from app.local.ask.routines import facts, research, service
from app.local.ask.routines import store as s
from app.local.checkins import schedule as checkins
from app.local.checkins.store import Checkins
from app.local.context import device_zone, zone
from app.local.voice import spoken_time as st

log = logging.getLogger("app.local.ask.routines.prompt")

LINE_EVENT, OPEN_EVENT = "notification.line", "routine.open"
ROUTE = "routine"
AGAIN = timedelta(minutes=15)
NOT_NOW = timedelta(minutes=5)          # after the gate said no, before it is asked again
MOST_ASKS = 3
FETCH = timedelta(minutes=1)            # for a voice client to fetch the line
ANSWER = timedelta(minutes=2)
READ_OUT = 3
_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_READ = re.compile(r"\b(?:read|tell me|say them|hear)\b", re.I)
_LATER = re.compile(r"\b(?:later|not now|another time|afterwards|in a bit|not yet)\b", re.I)
_LOOK = re.compile(r"\b(?:show|open|look|let's see|go ahead)\b", re.I)
OPENED, WAITS, NOTHING = "It's open in the app.", "All right. It waits for you.", "There is nothing to read out any more."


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


def line_of(name: str, title: str, shown: int, delivery: dict, local: datetime) -> str:
    """The one sentence, from the hour, the name Vox calls the person, the routine's name and a count. Nothing of what was found."""
    hello = "Morning" if local.hour < 12 else "Afternoon" if local.hour < 18 else "Evening"
    called = str(delivery.get("spoken_name") or "").strip() or title
    count = _NUMBERS[shown] if 0 < shown < len(_NUMBERS) else str(shown)
    word = str(delivery.get("item_word") or "").strip()
    return f"{hello}{f', {name}' if name else ''}. Your {called} is in, {count} new{f' {word}' if word else ''}. Want to look?"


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
        if (why := await checkins.blocked_by(app, book, await book.settings(), now)) is not None:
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
        asked[ident] = _Asked(tenancy.current_tenant(), x["routine"], x["number"], line_of(name, x["title"], x["shown"], x["delivery"], local), now)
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


class PromptDialog:
    """The turn after the question. Rules only, asked before any model, and only while a question of ours waits."""

    def __init__(self, app) -> None:
        self._app = app

    def _waits(self) -> _Asked | None:
        asked = _held(self._app, "routine_asked").get(tenancy.current_tenant())
        return asked if asked is not None and _now(self._app) - asked.at <= ANSWER else None

    def has_pending(self, _session_id: str) -> bool:
        return self._waits() is not None

    def forget(self) -> None:
        for name in ("routine_asked", "routine_lines", "routine_not_before"):
            _held(self._app, name).clear()

    async def answered(self, text: str) -> list[str] | None:
        """The sentences, or None when no question of ours waits or the words are no answer to it."""
        asked = self._waits()
        if asked is None:
            return None
        _held(self._app, "routine_asked").pop(asked.tenant, None)
        kind, more = st.classify_reply(text)
        if _READ.search(text):
            return await self._read(asked)
        if _LATER.search(text) or kind is st.ReplyKind.NO and not more:
            log.info("routine: answered=later id=%s", asked.routine)
            return [WAITS]
        if kind is st.ReplyKind.YES and not more or _LOOK.search(text):
            events.publish(OPEN_EVENT, {"routineId": asked.routine, "number": asked.number})
            log.info("routine: answered=open id=%s", asked.routine)
            return [OPENED]
        return None

    async def _read(self, asked: _Asked) -> list[str]:
        store = s.Store.for_app(self._app)
        run = await store.run(asked.routine, asked.number)
        found = (await store.items(asked.routine)).get(run["id"], []) if run else []
        if not found:
            return [NOTHING]
        said = [facts.by_ear({"title": x["title"], **x["fields"]}) for x in found[:READ_OUT]]
        await service.seen(self._app, asked.routine, asked.number)
        log.info("routine: answered=read id=%s said=%d", asked.routine, len(said))
        opening = "Here it is." if len(found) == 1 else f"Here are the first {_NUMBERS[len(said)]}." if len(found) > len(said) else "Here they are."
        return [opening, *said, *(["The rest is in the app."] if len(found) > len(said) else [])]
