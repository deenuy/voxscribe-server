"""What Vox says about its own work: counted from rows, worded here, and no model (VOX-WCH-007, VOX-RSP-006).

A number that is said is a count over rows. What has no row was not done, and is not said.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import timedelta

from app.local.agents import records as r
from app.local.agents.store import AgentStore
from app.local.counting import form
from app.local.outbox import store as o
from app.local.responsibilities import lines
from app.local.responsibilities import questions as q
from app.local.responsibilities import store as s
from app.local.responsibilities.judge import independent
from app.local.responsibilities.look import now_of
from app.local.voice import spoken_time as st
from app.local.voice.delegate_lane import request_topic
from app.local.voice.reminder_store import device_zone, zone

NOT_WATCHING = "I'm not watching anything for you."
NOT_WORKING = "I'm not working on anything for you right now."
NOTHING_DONE = "I have done nothing for you by myself since yesterday."
NOTHING_LEFT_OUT = "I left nothing out."
NO_REASON = "I have told you nothing from a watch."
WORKING_ON = "I'm working on {topic}."
MORE = "And {count} more."
ENDED = {r.FINISHED: "finished", r.DELIVERED: "finished", r.FAILED: "failed", r.CANCELLED: "was stopped"}
SINCE, LATELY = timedelta(hours=24), timedelta(days=7)
ALOUD = 3                       # so many things are said, then the number of the rest
REASONS = {s.BEFORE: ("was from before you asked", "were from before you asked"), s.REPEATS: ("only repeated what I had told you", "only repeated what I had told you"),
           s.ENDED: ("came after the end", "came after the end"), s.OPINION: ("was an opinion", "were opinions"),
           s.OLD: ("looked back on something old", "looked back on something old"), s.DENIED: ("denied it", "denied it"),
           s.OTHER_ONE: ("was about somebody or something else", "were about somebody or something else")}


def some(things: Sequence[str]) -> list[str]:
    rest = len(things) - ALOUD
    return [*things[:ALOUD], *([MORE.format(count=st.number_words(rest))] if rest > 0 else [])]


def _times(n: int) -> str:
    return "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def left_out(f: s.Finding) -> str | None:
    """Why it was not told, as a code: the reason of its fate, or what it was instead of a sign."""
    if f.fate in (s.TOLD, s.ALREADY):
        return None
    return f.kind if f.fate == s.NOT_A_SIGN else f.fate


class Report:
    def __init__(self, app) -> None:
        self._app, self._store, self._now = app, s.Store.for_app(app), now_of(app)
        self._tz = zone(device_zone(getattr(app.state, "settings", None)))

    def _at(self, at) -> str:
        return st.say_moment(at, now=self._now, tz=self._tz)

    async def signs(self, w: s.Watch) -> list[s.Finding]:
        return [f for f in await self._store.findings(w.id) if f.kind in s.SIGNS and f.fate in (s.TOLD, s.REPEATS)]

    async def watch(self, w: s.Watch) -> list[str]:
        """What it is and since when; how often it looked and when last; what was seen; and what is wrong."""
        looks, signs = await self._store.looks(w.id), await self.signs(w)
        before = any(f.fate == s.ALREADY for f in await self._store.findings(w.id))
        said = [f"News of {lines.topic(w)}, since {self._at(w.created_at)}."]
        if looks.last_at is None:
            said.append("No look has worked yet.")
        else:
            said.append(f"I have looked {_times(looks.done)}, the last time {lines.ago(self._now - looks.last_at)}.")
        if signs:
            n = len(independent(signs))
            said.append(f"{lines.capital(st.number_words(n))} {form(n, 'source')} reported it so far, and it is not confirmed.")
        elif looks.last_at is not None:
            said.append("A report from before you asked says that it may have happened. Nothing new since." if before else "No sign yet.")
        if w.state == s.PAUSED:
            said.append("It is paused.")
        elif w.state == s.FAILING:
            said.append("None of its sources answers at the moment. I go on trying.")
        return said

    async def ended(self, w: s.Watch) -> str:
        looks = await self._store.looks(w.id)
        how = {s.BY_EVENT: "It was confirmed", s.BY_DATE: "Its day came", s.PERSON: "You stopped it"}[w.ended_by]
        return f"I looked {_times(looks.done)} for news of {lines.topic(w)}. {how} {self._at(w.ended_at)}."

    async def watching(self) -> list[str]:
        live = await self._store.live()
        if not live:
            return [NOT_WATCHING]
        if len(live) == 1:
            return await self.watch(live[0])
        said = [f"{lines.capital(st.number_words(len(live)))} things."]
        for w in live[:ALOUD]:
            said += await self.watch(w)
        return said + ([MORE.format(count=st.number_words(len(live) - ALOUD))] if len(live) > ALOUD else [])

    async def _runs(self, *, ended: bool, busy_with: Sequence[str]) -> list[str]:
        runs = await AgentStore.for_app(self._app).runs(limit=50)
        done = [f"{lines.capital(request_topic(x.request))}: that {ENDED[x.state]}." for x in runs
                if ended and x.state in ENDED and x.finished_at is not None and x.finished_at >= self._now - SINCE]
        return [*done, *(WORKING_ON.format(topic=request_topic(x)) for x in (*busy_with, *(x.request for x in runs if x.state in r.OPEN_STATES)))]

    async def doing(self, busy_with: Sequence[str]) -> list[str]:
        live = await self._store.live()
        runs = await self._runs(ended=False, busy_with=busy_with)
        return [*(await self.watching() if live else []), *some(runs)] or [NOT_WORKING]

    async def done(self, busy_with: Sequence[str]) -> list[str]:
        live, ended = await self._store.live(), await self._store.ended(self._now - LATELY)
        said = some([await self.ended(w) for w in ended])
        said += await self.watching() if live else []
        return [*said, *some(await self._runs(ended=True, busy_with=busy_with))] or [NOTHING_DONE]

    async def _latest(self) -> list[s.Watch]:
        return await self._store.live() or await self._store.ended(self._now - LATELY, limit=1)

    async def left_out(self) -> list[str]:
        why: Counter[str] = Counter()
        for w in await self._latest():
            why.update(x for f in await self._store.findings(w.id) if (x := left_out(f)) is not None)
        if not why:
            return [NOTHING_LEFT_OUT]
        parts = [f"{st.number_words(n)} {REASONS.get(code, ('was no sign', 'were no sign'))[n > 1]}" for code, n in why.most_common()]
        total = sum(why.values())
        listed = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
        return [f"{lines.capital(st.number_words(total))} {form(total, 'text')}: {listed}.", "The Agents screen lists them."]

    async def why(self) -> list[str]:
        async with self._store.transaction() as conn:
            row = await (await conn.execute("SELECT key, ref FROM notifications WHERE kind = %s AND state IN ('told', 'seen') ORDER BY created_at DESC LIMIT 1",
                                            (o.WATCH,))).fetchone()
        w = await self._store.get(row[1]) if row else None
        if w is None:
            return [NO_REASON]
        said = [f"You asked me {self._at(w.created_at)} to look out for {lines.topic(w)}."]
        about = row[0].split(":")
        f = await self._store.finding(about[3]) if about[2] in lines.WITH_FINDING else None
        if f is not None:
            said.append(f"I found it {self._at(f.found_at)} at {f.publisher}{lines.on(f.published_at, self._now, self._tz)}.")
            said.append(f'It rests on these words: "{f.rests_on.rstrip(".")}".' if f.rests_on else "I could not check what it says.")
        return said


async def answer(app, kind: str, *, busy_with: Sequence[str] = ()) -> list[str]:
    """`busy_with`: what this conversation handed over and is still being looked up."""
    report = Report(app)
    if kind == q.WATCHING:
        return await report.watching()
    if kind == q.LEFT_OUT:
        return await report.left_out()
    if kind == q.WHY:
        return await report.why()
    return await (report.doing if kind == q.DOING else report.done)(busy_with)
