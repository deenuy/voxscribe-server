"""From something noticed to something told, once (VOX-AGT-025). One of the keepers of the due scheduler, which is the only one there is.

A pass comes every five minutes, and when a row is due:

    past its end        dropped, or off the screen
    a line that was asked for       said: told. Somebody speaks or is in a call: again in a minute. Anything else: a card
    notice              the calendar (the look ahead of app/local/occasions/ reads it), the promises, the drive for what is soon at a saved place
    keep                a row for each new thing, by its key. What is not so any more is withdrawn. What matters little waits for the brief
    tell                the most important one that nothing holds back (gate.py): by voice when the person allowed that and their voice client
                        may speak, else as a card on Home. What is worth a word at that moment only gets a banner too

Every way of telling is a row of the outbox before it is used (app/local/outbox/), so a stop in between tells nothing twice. A phone is the
outbox's own fourth way (app/local/phone/). A calendar that cannot be read changes nothing and tells nothing.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime, timedelta

from app.local import events as stream
from app.local import tenancy
from app.local.chief_of_staff import context as working
from app.local.chief_of_staff.commitments import Commitments
from app.local.moods import service as moods
from app.local.nudges import detectors, gate, travel, words
from app.local.nudges import store as s
from app.local.occasions.look import LookAhead
from app.local.occasions.tell import ANSWER, LINE_EVENT, STILL_KNOWN, Opening
from app.local.outbox import store as o
from app.local.places.saved import SavedPlaces
from app.local.tools.network import product_mode
from app.local.voice.adapters.gate_policy import passes

log = logging.getLogger("app.local.nudges")

CHANGED = "nudge.changed"
EVERY = timedelta(minutes=5)
FRESH = timedelta(minutes=1)            # how old the calendar may be when something is told from it
CALENDAR_S = 4.5
KEPT_AHEAD = timedelta(minutes=70)      # a row is made this long before it is told
SOON_AGAIN, LATER_AGAIN = timedelta(minutes=1), timedelta(minutes=15)
ASK_AGAIN = timedelta(minutes=20)       # an older drive is asked for once more before it is told
FOR_THE_BRIEF = timedelta(hours=26)
MOST_ASKED = 2                          # questions to Google for one entry, and tries by voice for one nudge are few too
MOST_TRIES = 5
BUSY = ("person_speaking", "in_conversation", "microphone_in_use")       # it passes. Anything else: nobody is there to hear it


def on(app) -> bool:
    settings = getattr(getattr(app, "state", None), "settings", None)
    return bool(getattr(settings, "nudges", False)) and product_mode(app) == "personal"


def replan(app) -> None:
    scheduler = getattr(app.state, "due_scheduler", None)
    if scheduler is not None:
        scheduler.notify()


def changed(n: s.Nudge) -> None:
    stream.publish(CHANGED, {"nudgeId": n.id, "kind": n.kind, "status": n.status})


def notice_key(n: s.Nudge) -> str:
    """Names one telling: the nudge, and how often the person asked to hear it again. The kind is in it for a phone (outbox/banner.py)."""
    return f"{o.NUDGE}:{n.kind}:{n.id}:{n.payload.get('again', 0)}"


def aloud(app, n: s.Nudge, now: datetime) -> str:
    """The words for the ear, for a banner and for a list: no title, no name. With the minutes of the drive as long as they are held."""
    said = n.payload.get("spoken", "")
    if n.kind == s.LEAVE and "leaveAt" in n.payload:
        drive = travel.held(app, n.dedupe_key)
        said = words.leave(n.payload.get("title", ""), datetime.fromisoformat(n.payload["aboutAt"]), datetime.fromisoformat(n.payload["leaveAt"]), now,
                           LookAhead.of(app).zone(), drive.minutes if drive else None)[1]
    return f"{words.SAMPLE} {said}" if n.sample else said


def offer(n: s.Nudge, now: datetime) -> str:
    """The one thing it offers. Nothing when it is time to go already."""
    late = n.kind == s.LEAVE and "leaveAt" in n.payload and datetime.fromisoformat(n.payload["leaveAt"]) - now <= timedelta(minutes=2)
    return "" if late else words.OFFER[n.kind]


class Keeper:
    def __init__(self, app) -> None:
        self._app, self._look = app, LookAhead.of(app)
        self._looked: dict[str | None, datetime] = {}
        self._one = asyncio.Lock()

    @property
    def _store(self) -> s.Nudges:
        return s.Nudges.for_app(self._app)

    @property
    def _outbox(self) -> o.Outbox:
        return o.Outbox.for_app(self._app)

    # ── for the scheduler (AlsoDue) ──────────────────────────────────────────

    async def next_at(self) -> datetime | None:
        if not on(self._app):
            return None
        now = self._look.now()
        times = [n.deliver_after for n in await self._store.in_state(s.WAITING, s.ASKING)]
        times.append(self._looked.get(tenancy.current_tenant(), now) + EVERY)
        return max(min(times), now + timedelta(seconds=5))

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if not on(self._app) or self._one.locked():
            return None
        now, last = self._look.now(), self._looked.get(tenancy.current_tenant())
        if last is None or now - last >= EVERY or any(n.deliver_after <= now for n in await self._store.in_state(s.WAITING, s.ASKING)):
            return self._pass
        return None

    async def _pass(self) -> None:
        async with self._one:
            now = self._look.now()
            self._looked[tenancy.current_tenant()] = now
            for n in await self._store.over(now):
                changed(n)
            for n in await self._store.in_state(s.ASKING):
                await self._after_asking(n, now)
            await self._keep(now)
            await self._tell(now)
        replan(self._app)

    # ── noticing, and keeping it once ────────────────────────────────────────

    async def _events(self, now: datetime, ctx: working.WorkingContext) -> list | None:
        """The entries of the next two days, or None when the calendar was not read lately."""
        await self._look.fresh(within=FRESH, wait_s=CALENDAR_S)
        seen = self._look.seen
        return detectors.tidy(seen.events, ctx) if seen.good_at is not None and now - seen.good_at <= STILL_KNOWN else None

    async def _notice(self, now: datetime) -> tuple[list[s.Candidate], set[str]]:
        """(what there is, the kinds that could be looked at)."""
        ctx, tz, prefs = await working.read(self._app), self._look.zone(), await self._store.prefs()
        wanted = {kind for kind, p in prefs.items() if p.enabled}
        found, looked = [], set(s.KINDS) - wanted           # a kind that is switched off has nothing: its rows go
        owed = await Commitments.for_app(self._app).in_force()
        if s.COMMITMENT in wanted:
            found += detectors.promises(owed, ctx, now, tz)
            looked.add(s.COMMITMENT)
        entries = await self._events(now, ctx) if wanted - {s.COMMITMENT} else None
        if entries is None:
            return found, looked
        looked |= wanted
        if s.CONFLICT in wanted:
            found += detectors.conflicts(entries, ctx, now, tz)
        going = await self._leaving(entries, now, tz) if s.LEAVE in wanted else []
        found += going
        if s.MEETING in wanted:         # who is told when to leave does not hear ten minutes before that it begins
            on_the_way = {c.payload["entry"] for c in going}
            found += [c for c in detectors.meetings(entries, owed, ctx, now, tz) if c.payload["entry"] not in on_the_way]
        return found, looked

    async def _leaving(self, entries: list, now: datetime, tz) -> list[s.Candidate]:
        """The drive is asked of Google once for an entry, and once more shortly before it is told."""
        if not travel.there():
            return []
        out = []
        for e, place in detectors.visits(entries, await SavedPlaces.for_app(self._app).all(), now):
            key = f"{s.LEAVE}:{detectors.entry(e)}"
            row = (await self._store.by_keys([key])).get(key)
            if row is not None and row.status == s.SKIPPED:
                continue
            p = row.payload if row is not None else {}
            asked, at = p.get("asked", 0), datetime.fromisoformat(p["leaveAt"]) if "leaveAt" in p else None
            again = row is not None and row.status == s.WAITING and row.deliver_after - detectors.WARN <= now and asked < MOST_ASKED and now - datetime.fromisoformat(p["askedAt"]) >= ASK_AGAIN
            if row is None or again:
                drive = await travel.ask(self._app, place, e.start - detectors.SPARE, now)
                p = {"asked": asked + 1, "askedAt": now.isoformat(), "url": drive.url if drive else p.get("url")}
                if drive is not None:
                    travel.hold(self._app, key, drive)
                    at = detectors.leave_at(e.start, drive.minutes)
                elif row is None:       # no answer: nothing is said about it, and it is not asked for again
                    await self._store.add(s.Candidate(s.LEAVE, key, detectors.LEAVING, now, e.start, {**p, "entry": detectors.entry(e)}), s.SKIPPED)
                    continue
            if at is not None:
                out.append(detectors.leaving(e, at, now, tz, **{k: p[k] for k in ("asked", "askedAt", "url") if k in p}))
        return out

    async def _keep(self, now: datetime) -> None:
        found, looked = await self._notice(now)
        for n in await self._store.gone(looked, [c.key for c in found]):
            await self._take_back(n)
        # The drive was asked for: its row holds that, however far off it is, or Google would be asked with every pass.
        soon = [c for c in found if c.kind == s.LEAVE or c.deliver_after <= now + KEPT_AHEAD]
        there = await self._store.by_keys([c.key for c in soon])
        for c in soon:
            if (old := there.get(c.key)) is None:
                status = s.BRIEFING if c.priority < detectors.LOW else s.WAITING if await self._store.turn(c.kind) else s.SKIPPED
                if status == s.BRIEFING:            # the next brief may be a day away
                    c = replace(c, expires_at=max(c.expires_at, now + FOR_THE_BRIEF))
                made = await self._store.add(c, status)
                log.info("nudges: noticed id=%s kind=%s priority=%d status=%s", made.id if made else "-", c.kind, c.priority, status)
            elif old.status == s.BRIEFING and c.priority >= detectors.LOW:      # it came nearer, and matters now
                await self._store.move(old, s.WAITING, payload=c.payload, priority=c.priority, deliver_after=c.deliver_after, expires_at=c.expires_at)
            elif old.status == s.WAITING:       # its words are of this minute. When the drive got shorter it is told later
                later = {"deliver_after": c.deliver_after} if c.kind == s.LEAVE and not old.payload.get("again") and c.deliver_after > now else {}
                await self._store.move(old, s.WAITING, payload=c.payload, priority=c.priority, expires_at=c.expires_at, **later)

    async def _take_back(self, n: s.Nudge) -> None:
        notice = await self._outbox.about_key(notice_key(n))
        if notice is not None:
            await self._outbox.withdraw(notice.id)
        changed(n)
        log.info("nudges: withdrawn id=%s kind=%s", n.id, n.kind)

    # ── telling ──────────────────────────────────────────────────────────────

    async def _tell(self, now: datetime) -> None:
        """One at a time, the most important first. The next pass comes for the others."""
        waiting = await self._store.in_state(s.WAITING)
        due = [n for n in waiting if n.deliver_after <= now]
        if not due:
            return
        entries = detectors.tidy(self._look.seen.events, working.WorkingContext())
        shut = await gate.closed(self._app, now)
        told = False
        for n in due:
            why = "one_at_a_time" if told else None if n.sample else shut or await gate.held(self._app, n, waiting, entries, now)
            if why is None:
                await self.tell(n, now)
                told = True
                continue
            await self._store.move(n, s.WAITING, deliver_after=now + (SOON_AGAIN if n.kind in s.TIMELY or told else LATER_AGAIN))
            log.info("nudges: held id=%s kind=%s reason=%s", n.id, n.kind, why)

    async def tell(self, n: s.Nudge, now: datetime) -> None:
        said = aloud(self._app, n, now)
        notice, _new = await self._outbox.put(key=notice_key(n), kind=o.NUDGE, ref=n.id, text=said if said and passes(self._app, said) else None, now=now,
                                              about_at=datetime.fromisoformat(n.payload["aboutAt"]), until_at=n.expires_at)
        if await self._store.spoken() and (await moods.for_checkin(self._app)).aloud and stream.somebody_listens() and n.payload.get("tries", 0) < MOST_TRIES:
            asked = await self._store.move(n, s.ASKING, only_from=(s.WAITING,), payload={"tries": n.payload.get("tries", 0) + 1}, deliver_after=now + ANSWER)
            if asked is not None and await self._outbox.begin(notice.id, o.VOICE, now):
                stream.publish(LINE_EVENT, {"notificationId": notice.id})
                log.info("nudges: a voice client was asked id=%s kind=%s", n.id, n.kind)
                return
            n = asked or n
        await self._card(n, notice, now)

    async def _card(self, n: s.Nudge, notice: o.Notice, now: datetime, *, how: str = "card") -> None:
        shown = await self._store.move(n, s.DELIVERED, only_from=(s.WAITING, s.ASKING), payload={"how": how}, delivered_at=now)
        if shown is None:
            return
        await self._outbox.begin(notice.id, o.LIST, now)
        if how == "card" and n.kind in s.TIMELY:
            await self._outbox.ask_banner(notice, now)
        changed(shown)
        log.info("nudges: told id=%s kind=%s how=%s sample=%s", n.id, n.kind, how, n.sample)

    async def _after_asking(self, n: s.Nudge, now: datetime) -> None:
        """What became of the line that a voice client was asked to say."""
        notice = await self._outbox.about_key(notice_key(n))
        if notice is None:
            await self._store.move(n, s.WAITING, deliver_after=now)
            return
        voice = next((t for t in reversed(await self._outbox.tries(notice.id)) if t.channel == o.VOICE), None)
        if voice is None or voice.state == o.ASKED:
            if voice is not None and now - voice.began_at < ANSWER:
                return
            await self._outbox.receipt(notice.id, o.VOICE, o.REFUSED, now, reason="no_answer")
            await self._card(n, notice, now)
        elif voice.state == o.GIVEN:            # it is being said: looked at again until the receipt is there, or nobody knows any more
            await self._store.move(n, s.ASKING, deliver_after=now + ANSWER)
        elif voice.state == o.REFUSED and voice.reason in BUSY:
            # Talk in the room can be a radio, so that ends in a card after a few tries. A call or a conversation is waited for.
            tries = n.payload.get("tries", 1) - (voice.reason != "person_speaking")
            await self._store.move(n, s.WAITING, payload={"tries": tries}, deliver_after=now + SOON_AGAIN)
            log.info("nudges: held id=%s kind=%s reason=%s", n.id, n.kind, voice.reason)
        else:
            await self._card(n, notice, now, how="voice" if voice.state in (o.SAID, o.SEEN, o.UNKNOWN) else "card")


class NudgeTeller:
    """What the route of the voice client asks (routers/notifications.py)."""

    def __init__(self, app) -> None:
        self._app = app

    async def opening(self, notice: o.Notice) -> Opening | None:
        """The line, when the nudge is still to be told. An answer is listened for."""
        from app.local.nudges import answers

        now = LookAhead.of(self._app).now()
        n = await s.Nudges.for_app(self._app).get(notice.ref)
        if n is None or n.status != s.ASKING or n.expires_at <= now or not aloud(self._app, n, now):
            return None
        ask = offer(n, now)
        answers.expect(self._app, n, now)
        return Opening(f"{aloud(self._app, n, now)} {ask}".strip(), words.CALLED[n.kind] + ".", bool(ask), bool(ask))

    async def given(self, notice_id: str) -> bool:
        return await o.Outbox.for_app(self._app).give(notice_id, LookAhead.of(self._app).now())
