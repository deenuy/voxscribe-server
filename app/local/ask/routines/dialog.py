"""What a person says to Vox about their routines, and what Vox says back (VOX-GOL-005). Rules only, asked before any model, and every
sentence is made by code from rows.

    after "want to look?"            yes: the app opens the result. "read them": the first three are said (spoken.brief). "later": it stays unread
    after the three were said        "tell me more about the second one", "skip that", "save it": of the finds of that time, as they were kept
    "what routines do I have?"       their names, when each works, and which is paused
    "did my job search run?"         when it last worked and what came of it
    "tell me the results of my job routine"     the first three of its last time with something new
    "pause my job routine"           read back, and paused only after a clear yes. A routine is made in the chat, not here

Which routine is meant is found by the words of its name. Nothing here holds a word of the person in a log or an event.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from app.local import counting, events, tenancy
from app.local.ask import offline, scout
from app.local.ask.routines import research, service, spoken, words
from app.local.ask.routines import store as s
from app.local.ask.routines.prompt import ANSWER, OPEN_EVENT, ROUTE, _held, _now
from app.local.context import zone
from app.local.voice import spoken_time as st

__all__ = ["ROUTE", "PromptDialog"]
log = logging.getLogger("app.local.ask.routines.dialog")

TALK = timedelta(minutes=3)             # after finds were said, "the second one" still means one of them
OPENED, WAITS, NOTHING = "It's open in the app.", "All right. It waits for you.", "There is nothing to read out any more."
_READ = re.compile(r"\b(?:read|tell me|say them|hear|highlights)\b", re.I)
_LATER = re.compile(r"\b(?:later|not now|another time|afterwards|in a bit|not yet)\b", re.I)
_LOOK = re.compile(r"\b(?:show|open|look|let's see|go ahead)\b", re.I)
_MORE = re.compile(r"\b(?:more|details?|tell me about|what about|how about|again)\b", re.I)
_SKIP = re.compile(r"\b(?:skip|pass on|drop|not interested|not for me)\b", re.I)
_SAVE = re.compile(r"\b(?:save|keep|bookmark|shortlist)\b", re.I)
_UNDO = re.compile(r"\b(?:undo|unsave|unskip|take that back)\b", re.I)
_THAT = re.compile(r"\b(?:that|it|this|that one|this one)\b", re.I)
_WHICH = {**{w: n for n, w in enumerate(spoken.ORDINALS)}, **{w: n - 1 for n, w in enumerate(counting.NUMBERS) if n}, "1": 0, "2": 1, "3": 2, "4": 3, "5": 4}
_ROUTINE = re.compile(r"\broutines?\b", re.I)
_ITS_WORK = re.compile(r"\b(?:search|roundup|round up|digest)\b", re.I)
_LIST = re.compile(r"\b(?:what|which) routines\b|\b(?:list|tell me|what are|show me) my routines\b|\bdo i have (?:any )?routines\b", re.I)
_RAN = re.compile(r"^(?:did|has|have|is|when did)\b.*\b(?:run|ran|running|finish(?:ed)?|work(?:ed)?|done)\b", re.I)
_PAUSE = re.compile(r"^(?:(?:please|vox|hey vox|can you|could you|would you)[\s,]+)*(?:pause|stop|suspend|hold|turn off|switch off)\b", re.I)
_RESULTS = re.compile(r"\b(?:results?|finds?|findings)\b|\bwhat did\b.*\bfind\b|\bwhat(?:'s| is) new\b.*\b(?:from|in|with)\b", re.I)
_WHY = {"search_unavailable": "The search did not answer.", "search_empty": "The search found nothing at all.", "interrupted": "A restart of the engine cut it off.",
        "missed": "The engine was off at that time.", "cut_off": "It was cut off before it ended."}


@dataclass(frozen=True)
class _Talk:
    """The finds that were just said, so that "the second one" means one of them; or a routine that is paused on a yes."""
    routine: str
    run: str
    items: tuple
    at: datetime
    last: int | None = None
    pause: bool = False


def _terms(text: str) -> set[str]:
    return {w[:-1] if w.endswith("s") and len(w) > 3 else w for w in offline.terms(text)}


def _meant(routines: list[s.Routine], text: str, loose: bool = False) -> s.Routine | None:
    """The routine whose name shares most words with what was said. None: no one does, or two do as well. With one routine only, the word
    "routine" means it, and for a question (`loose`) "search" or "roundup" does too."""
    said = _terms(text)
    scored = sorted(((len(said & _terms(f"{r.title} {r.delivery.get('spoken_name') or ''} {r.delivery.get('item_word') or ''}")), r) for r in routines), key=lambda x: -x[0])
    if scored and scored[0][0] and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return routines[0] if len(routines) == 1 and (_ROUTINE.search(text) or loose and _ITS_WORK.search(text)) else None


def _day(at: datetime, now: datetime, tz) -> str:
    at, now = at.astimezone(tz), now.astimezone(tz)
    days = (now.date() - at.date()).days
    day = "today" if days == 0 else "yesterday" if days == 1 else f"on {at:%A}" if 1 < days < 7 else "tomorrow" if days == -1 else f"on {at:%A}" if -7 < days < -1 else f"on {at.day} {at:%B}"
    return f"{day} at {at.hour}:{at.minute:02d}"


def _called(r: s.Routine, first: bool = True) -> str:
    """The name Vox calls a routine by. `first`: it begins a sentence."""
    name = spoken.clean(str(r.delivery.get("spoken_name") or "").strip() or r.title)
    return f"{name[:1].upper()}{name[1:]}" if first else name


class PromptDialog:
    """The turn router asks this before anything else (turns/router.py). None: the words are not about a routine, and the turn goes on."""

    def __init__(self, app) -> None:
        self._app = app

    def _waits(self):
        asked = _held(self._app, "routine_asked").get(tenancy.current_tenant())
        return asked if asked is not None and _now(self._app) - asked.at <= ANSWER else None

    def _talk(self) -> _Talk | None:
        talk = _held(self._app, "routine_talk").get(tenancy.current_tenant())
        return talk if talk is not None and _now(self._app) - talk.at <= (ANSWER if talk.pause else TALK) else None

    def _keep(self, talk: _Talk | None) -> None:
        held = _held(self._app, "routine_talk")
        if talk is None:
            held.pop(tenancy.current_tenant(), None)
        else:
            held[tenancy.current_tenant()] = replace(talk, at=_now(self._app))

    def has_pending(self, _session_id: str) -> bool:
        return self._waits() is not None or ((talk := self._talk()) is not None and talk.pause)

    def forget(self) -> None:
        for name in ("routine_asked", "routine_lines", "routine_not_before", "routine_talk"):
            _held(self._app, name).clear()

    async def answered(self, text: str) -> list[str] | None:
        """The sentences, or None when the words are no answer to a question of ours and ask nothing about a routine."""
        if not research.on(self._app):
            return None
        if (talk := self._talk()) is not None and talk.pause:
            return await self._pause(talk, text)
        if (asked := self._waits()) is not None:
            _held(self._app, "routine_asked").pop(asked.tenant, None)
            kind, more = st.classify_reply(text)
            if _READ.search(text):
                return await self._read(asked.routine, asked.number)
            if _LATER.search(text) or kind is st.ReplyKind.NO and not more:
                log.info("routine: answered=later id=%s", asked.routine)
                return [WAITS]
            if kind is st.ReplyKind.YES and not more or _LOOK.search(text):
                events.publish(OPEN_EVENT, {"routineId": asked.routine, "number": asked.number})
                log.info("routine: answered=open id=%s", asked.routine)
                return [OPENED]
        if talk is not None and (said := await self._about_one(talk, text)) is not None:
            return said
        if (said := await self._about_routines(text)) is not None:
            return said
        return await scout.asked_aloud(self._app, text, self._read)

    # ── the finds of one time ────────────────────────────────────────────────

    async def _read(self, routine: str, number: int | None) -> list[str]:
        """The first three of a time, and from here on "the second one" means one of them. It counts as opened."""
        store = s.Store.for_app(self._app)
        r, runs = await store.get(routine), await store.history(routine)
        run = next((x for x in runs if x["outcome"] == s.NEW and (number is None or x["number"] == number)), None)
        found = await store.kept(run["id"]) if run else []
        if r is None or not found:
            return [NOTHING]
        await service.seen(self._app, routine, run["number"])
        self._keep(_Talk(routine, run["id"], tuple(found), _now(self._app)))
        log.info("routine: read out id=%s number=%d finds=%d", routine, run["number"], len(found))
        brief = spoken.brief(found, in_chat=research.wants(r, "chat"))
        return brief if r.owner is None else [f"{spoken.clean(r.owner)} found {spoken.counted(len(found), str(r.delivery.get('item_word') or ''))}.", *brief[1:]]

    def _which(self, talk: _Talk, text: str) -> int | None:
        said = offline.terms(text) + re.findall(r"\b\d\b", text)
        if "last" in said:
            return len(talk.items) - 1
        if (n := next((_WHICH[w] for w in said if w in _WHICH), None)) is not None:
            return n if n < len(talk.items) else None
        named = [i for i, x in enumerate(talk.items) if _terms(text) & (_terms(str(x["fields"].get("company") or "")) or _terms(x["title"]))]
        return named[0] if len(named) == 1 else talk.last if _THAT.search(text) else None

    async def _about_one(self, talk: _Talk, text: str) -> list[str] | None:
        mark = "clear" if _UNDO.search(text) else "skip" if _SKIP.search(text) else "save" if _SAVE.search(text) else None
        if mark is None and not _MORE.search(text):
            return None
        n = self._which(talk, text)
        if n is None and len(talk.items) == 1:
            n = 0
        if n is None:
            self._keep(talk)
            return [f"Which one? Say the first{', the second' if len(talk.items) > 2 else ''} or the {spoken.ORDINALS[min(len(talk.items), spoken.TOP) - 1]}."]
        self._keep(replace(talk, last=n))
        if mark is None:
            return spoken.more(talk.items[n], n)
        await service.mark(self._app, talk.routine, talk.run, talk.items[n]["key"], mark)
        await service.tell(self._app, talk.routine)
        log.info("routine: a find was marked id=%s mark=%s", talk.routine, mark)
        return [{"save": f"Saved the {spoken.ORDINALS[n]} one. It is marked in the app.", "skip": f"Skipped the {spoken.ORDINALS[n]} one.", "clear": f"The {spoken.ORDINALS[n]} one has no mark any more."}[mark]]

    # ── the routines themselves ──────────────────────────────────────────────

    async def _about_routines(self, text: str) -> list[str] | None:
        asks = "list" if _LIST.search(text) else "pause" if _PAUSE.search(text) else "ran" if _RAN.search(text) else "results" if _RESULTS.search(text) else None
        if asks is None:
            return None
        store, now = s.Store.for_app(self._app), _now(self._app)
        routines = await store.all()
        if asks == "list":
            if not routines:
                return ["You have no routines yet. You can set one up in the chat."]
            told = [f"{_called(r)}, {words.When(r.days, r.at_minute)}{'' if r.state == s.ACTIVE else ', paused'}." for r in routines[:4]]
            return [f"You have {spoken.count(len(routines))} {counting.form(len(routines), 'routine')}.", *told]
        r = _meant(routines, text, loose=asks in ("ran", "results"))
        if r is None:
            if not _ROUTINE.search(text):
                return None                     # "pause the music", "did the build run": not ours
            return ["You have no routines yet."] if not routines else [f"Which routine do you mean: {' or '.join(_called(x, False) for x in routines[:3])}?"]
        if asks == "pause":
            if r.state != s.ACTIVE:
                return [f"{_called(r)} is already paused."]
            self._keep(_Talk(r.id, "", (), now, pause=True))
            return [f"Pause {_called(r, False)}, which runs {words.When(r.days, r.at_minute)}? Say yes to pause it."]
        if asks == "results" and r.kind == s.RESEARCH:
            said = await self._read(r.id, None)
            return [f"{_called(r)} is looking right now." if service.working(self._app, r.id) else f"{_called(r)} has found nothing new lately."] if said == [NOTHING] else said
        return [self._ran(r, await store.history(r.id), now)]

    def _ran(self, r: s.Routine, runs: list[dict], now: datetime) -> str:
        name, tz = _called(r), zone(r.zone)
        if service.working(self._app, r.id):
            return f"{name} is looking right now."
        last = next((x for x in runs if x["outcome"]), None)
        if last is None:
            return f"{name} has not run yet." + (f" Its first time is {_day(r.next_at, now, tz)}." if r.next_at else " It is paused.")
        when = _day(last["ended_at"], now, tz)
        if last["outcome"] == s.NEW:
            found = spoken.counted(last["shown"], str(r.delivery.get("item_word") or ""))
            return f"Yes. {name} ran {when} and found {found}.{'' if last['seen_at'] or r.kind != s.RESEARCH else ' You have not opened that yet.'}"
        if last["outcome"] == s.NOTHING_NEW:
            return f"Yes. {name} ran {when} and found nothing new."
        if last["outcome"] == s.NETWORK_OFF:
            return f"{name} was due {when}, and the web was turned off."
        return f"{name} ran {when}, and it did not go well. {_WHY.get(last['error'] or '', 'Something went wrong while it looked.')}"

    async def _pause(self, talk: _Talk, text: str) -> list[str] | None:
        """Only a clear yes pauses. Anything else leaves it on, and words that are no answer go on as a turn of their own."""
        self._keep(None)
        kind, more = st.classify_reply(text)
        r = await s.Store.for_app(self._app).get(talk.routine)
        if r is None or kind is st.ReplyKind.UNRELATED:
            return None
        if kind is not st.ReplyKind.YES or more:
            return [f"All right. {_called(r)} stays on."]
        await service.change(self._app, r.id, active=False)
        log.info("routine: paused by voice id=%s", r.id)
        return [f"Paused. {_called(r)} stays off until you turn it on again in the app."]
