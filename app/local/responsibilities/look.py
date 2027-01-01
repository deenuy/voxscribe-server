"""One look (VOX-WCH-002 to 006, VOX-SCH-004, 005). `look(app, watch_id, number)` reads all it needs from rows and says in how many
seconds it wants the next one, or None for never. Called twice with one number it does its work once and gives the same answer:
the row of the attempt has that number, and the answer in it.

    ask the sources that are due        nothing is written yet, and no lock is held
    find what is new and about it       code; without anything new no model is asked
    judge that                          a model on this machine, one text at a time, for JUDGE_S at most
    write it all down                   one transaction: the sources, the findings, the attempt, what there is to tell, the state, the
                                        next time. A stop before it leaves everything as it was, and the look is made again

The first answer of a source is its baseline: what is in it is from before, and is only told when it says that the event has
happened. A watch that has ended with a confirmed event reads the sources of record for a day more, to hear of a retraction.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

from app.local import cause
from app.local.outbox import store as o
from app.local.responsibilities import judge as j
from app.local.responsibilities import lines, sources
from app.local.responsibilities import store as s
from app.local.responsibilities.sources import Item, Source, SourceFailed
from app.local.responsibilities.timing import Next
from app.local.tools import runtime
from app.local.tools.watching import WATCH_LOOK
from app.local.voice.adapters.gate_policy import passes
from app.local.voice.reminder_store import device_zone, zone

log = logging.getLogger("app.local.responsibilities.look")

FIRST_S, JUDGE_FIRST_S = 8.0, 10.0      # the person waits for the first look: a source that is slower comes with the next one
FETCH_S, JUDGE_S = 60.0, 30.0
MOST_JUDGED, MOST_EARLY = 6, 3          # new texts of one look that a model reads; the newest of a baseline
BACKOFF = (1, 5, 15, 60)                # minutes, after a source failed so often
FAILS = 3                               # looks in a row without a source: the watch shows it
SILENT_AFTER, MONTH, AFTERWARDS = timedelta(hours=24), timedelta(days=30), timedelta(hours=24)
WORTH_TELLING = timedelta(days=14)
SLACK, GRACE = timedelta(seconds=1), timedelta(minutes=1)      # papers round the time of an article down
NETWORK = "network"


@dataclass
class Answer:
    source: Source
    state: s.SourceState
    items: list[Item] | None = None     # None: it failed
    baseline: bool = False


@dataclass(frozen=True)
class Message:
    stage: str
    finding: s.Finding | None = None
    others: tuple[s.Finding, ...] = ()

    def key(self, w: s.Watch, about: str = "") -> str:
        return f"watch:{w.id}:{self.stage}:{self.finding.id if self.finding else about}"


def now_of(app) -> datetime:
    clock = getattr(app.state, "clock", None)
    return clock() if clock is not None else datetime.now(UTC)


async def look(app, watch_id: str, number: int) -> Next | None:
    store, now = s.Store.for_app(app), now_of(app)
    w = await store.get(watch_id)
    if w is None:
        return None
    if number != w.next_look:           # it was made: the same answer again
        return await _answered(store, w, number)
    if w.state == s.DONE:
        return await _afterwards(app, store, w, now)
    if w.state not in s.LOOKED_AFTER:
        return None
    if w.until_at is not None and now >= w.until_at:
        await _over(app, store, w, now)
        return None
    s.tell_app(w.id, w.state)           # it looks now: a screen that shows who is at work reads it again
    known, states = await store.findings(w.id), await store.sources(w.id)
    first = not states
    answers = await _ask(app, w, states, now, FIRST_S if first else FETCH_S)
    found, early = _new(w, answers, known, now)
    fresh = await _judged(app, w, found, known, now, JUDGE_FIRST_S if first else JUDGE_S)
    before = await _judged(app, w, early, known, now, JUDGE_FIRST_S / 2, most=MOST_EARLY, unread=s.OLD)
    messages, findings = _what_to_tell(known, fresh, before)
    return await _write(app, store, w, now, answers, messages, findings)


async def _answered(store: s.Store, w: s.Watch, number: int, conn=None) -> Next | None:
    made, again_s = await store.answered(w.id, number, conn)
    return Next(again_s, number + 1) if made and again_s is not None else None


# ── asking the sources ───────────────────────────────────────────────────────


async def _ask(app, w: s.Watch, states: dict[str, s.SourceState], now: datetime, within_s: float, only: Sequence[Source] | None = None) -> list[Answer]:
    due = [x for x in (sources.for_watch(app, w) if only is None else only)
           if (state := states.get(x.id)) is None or state.next_at is None or state.next_at <= now + SLACK]
    return list(await asyncio.gather(*(_one(app, w, x, states.get(x.id) or s.SourceState(x.id), now, within_s) for x in due)))


async def _one(app, w: s.Watch, source: Source, state: s.SourceState, now: datetime, within_s: float) -> Answer:
    """Through the tool runtime: the network switch, the time limit and the audit row are those of every tool."""
    items: list[Item] = []
    wait: list[float | None] = []

    async def fetch(_args: dict) -> dict:
        try:
            with cause.because(cause.WATCH, w.id):
                items.extend(await sources.fetch(source, w, state.good_at, now))
        except SourceFailed as exc:
            wait.append(exc.wait_s)
            raise runtime.ToolFailed(exc.code) from None
        return {"result_count": min(len(items), 1000)}

    out = await runtime.call(app, WATCH_LOOK, {"source": source.id, "words": sources.query(w)[:300] if source.kind == sources.SEARCH else ""},
                             runtime.CallContext(None, None, task_id=w.id), fetch, timeout_ms=int(within_s * 1000))
    if out.executed:
        every = timedelta(seconds=w.every_s)
        return Answer(source, replace(state, tried_at=now, good_at=now, failures=0, error=None,
                                      next_at=now + (every if source.here else max(every, sources.LEAST_BETWEEN))), items, state.good_at is None)
    code = NETWORK if out.status == "refused" else out.error_code or "failed"
    if code in ("timeout", sources.BUSY):           # slow, or behind others: it comes with the next look
        return Answer(source, replace(state, tried_at=now, next_at=now + timedelta(seconds=15), error=code, failures=state.failures + (within_s > FIRST_S)))
    later = timedelta(seconds=wait[0]) if wait and wait[0] else timedelta(minutes=BACKOFF[min(state.failures, len(BACKOFF) - 1)])
    if source.here:
        later = min(later, timedelta(seconds=w.every_s))
    return Answer(source, replace(state, tried_at=now, next_at=now + later, failures=state.failures + 1, error=code[:40]))


# ── what is new ──────────────────────────────────────────────────────────────


def key_of(url: str) -> str:
    """The same address, whatever was hung on it to count visitors."""
    at = urlsplit(url)
    params = urlencode([(k, v) for k, v in parse_qsl(at.query) if not k.lower().startswith(("utm_", "fbclid", "gclid", "cmp", "ref"))])
    host = (at.hostname or "").removeprefix("www.")
    return hashlib.sha256(f"{host}{at.path.rstrip('/')}?{params}".encode()).hexdigest()[:32]


def _of_record(w: s.Watch, source: Source, item: Item) -> bool:
    """Said by the subject itself: a source of record, or a page of the site that the person gave as the company's own."""
    if source.record:
        return True
    own, host = ((urlsplit(x or "").hostname or "").removeprefix("www.") for x in (w.feed, item.url))
    return bool(own) and (host == own or host.endswith(f".{own}"))


Pairs = list[tuple[Item, s.Finding]]


def _new(w: s.Watch, answers: Sequence[Answer], known: Sequence[s.Finding], now: datetime) -> tuple[Pairs, Pairs]:
    """(texts since the watch began, texts from before), about the subject and the event, that no row has yet."""
    seen, found, early = {f.key for f in known}, [], []
    for a in answers:
        for item in a.items or ():
            if (key := key_of(item.url)) in seen or not j.candidate(w, item):
                continue
            seen.add(key)
            f = s.Finding(str(uuid.uuid4()), key, a.source.id, item.publisher, item.title, item.url, item.published_at, now, _of_record(w, a.source, item),
                          s.UNCHECKED, None, s.NOT_A_SIGN)
            old = item.published_at < w.created_at - GRACE if item.published_at is not None else a.baseline
            (early if old else found).append((item, f))

    def age(pair) -> datetime:
        return pair[1].published_at or now
    return sorted(found, key=age, reverse=True), sorted(early, key=age, reverse=True)


async def _judged(app, w: s.Watch, pairs: Pairs, known: Sequence[s.Finding], now: datetime, within_s: float, *, most: int = MOST_JUDGED,
                  unread: str = s.UNCHECKED) -> list[s.Finding]:
    """Each with its kind. What nearly repeats a title that was judged takes its kind: ten papers with one report cost one call."""
    until, out, asked = time.monotonic() + within_s, [], 0
    for item, f in pairs:
        same = None if f.record else next((x for x in (*out, *known) if x.rests_on and x.kind != s.UNCHECKED and x.fate not in (s.BEFORE, s.ALREADY)
                                           and j.alike(x.title, f.title) >= j.ALIKE), None)
        if same is not None:
            out.append(replace(f, kind=same.kind, rests_on=item.title if same.rests_on else None))
        elif asked >= most:
            out.append(replace(f, kind=unread))
        else:
            asked += 1
            said = await j.judge(app, w, item, now, within_s=until - time.monotonic())
            out.append(replace(f, kind=said.kind, rests_on=said.rests_on))
    return out


# ── what there is to tell ────────────────────────────────────────────────────


def _what_to_tell(known: Sequence[s.Finding], fresh: list[s.Finding], early: list[s.Finding]) -> tuple[list[Message], list[s.Finding]]:
    """Each level once. That a level was told is known from the findings: there is a sign, or there are two that do not copy."""
    messages: list[Message] = []
    if early:
        happened = [f for f in early if f.kind in (s.HAPPENED, s.ANNOUNCED)]
        best = next((f for f in happened if f.record), happened[0] if happened else None)
        if best is not None and not any(f.fate == s.ALREADY for f in known):
            messages.append(Message(lines.ALREADY, best))
        else:
            best = None
        early = [replace(f, fate=s.ALREADY if f is best else s.BEFORE) for f in early]
    old_signs = [f for f in known if f.kind in s.SIGNS and f.fate in (s.TOLD, s.REPEATS)]
    signs = [f for f in fresh if f.kind in s.SIGNS]
    confirmed = next((f for f in signs if f.record and f.kind in (s.HAPPENED, s.ANNOUNCED)), None)
    were, are = j.independent(old_signs), j.independent([*old_signs, *signs])
    told: set[str] = set()
    if confirmed is not None:
        messages.append(Message(lines.CONFIRMED, confirmed))
        told.add(confirmed.id)
    elif signs and len(are) > 1 and len(were) < 2:
        messages.append(Message(lines.SEVERAL, signs[0], tuple(are)))
        told |= {f.id for f in are}
    elif signs and not were:
        messages.append(Message(lines.FIRST, signs[0]))
        told.add(signs[0].id)
    unread = [f for f in fresh if f.kind == s.UNCHECKED]
    if unread:                          # no model could say what it is: it is told as that, and never kept silent
        earlier = [f for f in known if f.kind == s.UNCHECKED]
        if new := [f for f in j.independent([*earlier, *unread]) if f in unread]:
            messages.append(Message(lines.NOT_CHECKED, new[0], tuple(new)))
            told |= {f.id for f in new}
    fates = [replace(f, fate=s.TOLD if f.id in told else s.REPEATS if f.kind in (*s.SIGNS, s.UNCHECKED) else s.NOT_A_SIGN) for f in fresh]
    return messages, [*early, *fates]


# ── writing it down ──────────────────────────────────────────────────────────


async def _write(app, store: s.Store, w: s.Watch, now: datetime, answers: list[Answer], messages: list[Message], findings: list[s.Finding]) -> Next | None:
    ok = [a for a in answers if a.items is not None]
    ended, number = now_of(app), w.next_look
    ends = any(m.stage == lines.CONFIRMED for m in messages)
    async with store.transaction() as conn:
        still = await store.get(w.id, conn, lock=True)
        if still is None or still.state not in s.LOOKED_AFTER:
            log.info("look: id=%s was stopped meanwhile", w.id)
            return None                 # what this look found is not told
        if still.next_look != number:   # another call with this number was quicker
            return await _answered(store, w, number, conn)
        for a in answers:
            await store.save_source(conn, w.id, a.state)
        await store.save_findings(conn, w.id, findings)
        if ok:
            good_at = now
            if still.state == s.FAILING:
                await store.move(w.id, s.ACTIVE, s.ENGINE, now, reason="answers_again", conn=conn)
                if await _was_told(conn, f"watch:{w.id}:{lines.SILENT}:{_since(w)}"):
                    messages.append(Message(lines.WORKING))
        else:
            good_at = w.good_at
            # One source that is asked again and again while another waits for its time does not make the watch blind.
            blind = now - (w.good_at or w.created_at) >= FAILS * timedelta(seconds=w.every_s) or not w.good_at
            if still.state == s.ACTIVE and blind and await _failed_lately(conn, w.id) >= FAILS - 1:
                await store.move(w.id, s.FAILING, s.ENGINE, now, reason=answers[0].state.error if answers else "no_source", conn=conn)
            if now - (w.good_at or w.created_at) >= SILENT_AFTER:
                messages.append(Message(lines.SILENT))
        if ok and not messages and s.month_without(w, now, MONTH):
            messages.append(Message(lines.MONTH))
            await store.set(w.id, now, conn, asked_at=now)
        told = 0
        for m in messages:
            told += await _put(app, conn, w, m, m.key(w, _since(w) if m.stage == lines.SILENT else str(number)), now)
        outcome = s.LOOKED if ok else s.NETWORK_OFF if answers and all(a.state.error == NETWORK for a in answers) else s.NO_SOURCE
        again_s = _pause_s(app, w) if ends else _again_s(app, w, await store.sources(w.id, conn), now)
        await store.attempt(conn, w.id, number, due_at=w.next_look_at or now, started_at=now, ended_at=ended, outcome=outcome,
                            found=len(findings), told=told, again_s=again_s)
        await store.set(w.id, now, conn, next_look=number + 1, next_look_at=None if ends else now + timedelta(seconds=again_s), good_at=good_at)
        if ends:
            await store.move(w.id, s.DONE, s.ENGINE, now, reason=s.BY_EVENT, conn=conn)
    s.tell_app(w.id, s.DONE if ends else "looked")
    if told:
        replan(app)
    log.info("look: id=%s number=%d outcome=%s sources=%d found=%d told=%d", w.id, number, outcome, len(ok), len(findings), told)
    return Next(again_s, number + 1)


def _since(w: s.Watch) -> str:
    return str(int((w.good_at or w.created_at).timestamp()))


def _again_s(app, w: s.Watch, states: dict[str, s.SourceState], now: datetime) -> int:
    times = [states[x.id].next_at for x in sources.for_watch(app, w) if x.id in states and states[x.id].next_at is not None]
    at = min(times, default=now + timedelta(seconds=w.every_s))
    at = min(at, w.until_at) if w.until_at is not None else at
    return max(1, math.ceil((at - now).total_seconds()))


async def _put(app, conn, w: s.Watch, m: Message, key: str, now: datetime) -> int:
    tz = zone(device_zone(getattr(app.state, "settings", None)))
    text = lines.line(m.stage, w, m.finding, now=now, tz=tz, others=list(m.others))
    _, new = await o.Outbox.for_app(app).put(key=key, kind=o.WATCH, ref=w.id, now=now, about_at=now, until_at=now + WORTH_TELLING,
                                             text=text if passes(app, text) else None, conn=conn)
    if w.next_look == 1:                # the person waits for this look and hears it there (service.py); else it is told a little later
        await conn.execute("UPDATE notifications SET next_at = %s WHERE key = %s", (now + timedelta(seconds=45), key))
    return int(new)


async def _was_told(conn, key: str) -> bool:
    return await (await conn.execute("SELECT 1 FROM notifications WHERE key = %s", (key,))).fetchone() is not None


async def _failed_lately(conn, watch_id: str) -> int:
    """How many of the last looks, one after the other, had no source."""
    rows = await (await conn.execute("SELECT outcome FROM responsibility_attempts WHERE responsibility_id = %s ORDER BY number DESC LIMIT %s",
                                     (watch_id, FAILS))).fetchall()
    return next((n for n, (outcome,) in enumerate(rows) if outcome == s.LOOKED), len(rows))


def replan(app) -> None:
    if (scheduler := getattr(app.state, "due_scheduler", None)) is not None:
        scheduler.notify()


async def over(app, watch_id: str) -> bool:
    """The last day of a watch that nobody looks after, such as a paused one. False: it goes on, or has ended."""
    store, now = s.Store.for_app(app), now_of(app)
    w = await store.get(watch_id)
    if w is None or not w.live or w.until_at is None or now < w.until_at:
        return False
    await _over(app, store, w, now)
    return True


async def _over(app, store: s.Store, w: s.Watch, now: datetime) -> None:
    """The day that the person named has come."""
    async with store.transaction() as conn:
        if (after := await store.move(w.id, s.DONE, s.ENGINE, now, reason=s.BY_DATE, conn=conn)) is None or after.ended_by != s.BY_DATE:
            return
        await _put(app, conn, w, Message(lines.OVER), f"watch:{w.id}:{lines.OVER}:", now)
    s.tell_app(w.id, s.DONE)
    replan(app)


# ── after the end ────────────────────────────────────────────────────────────


def _pause_s(app, w: s.Watch) -> int:
    return w.every_s if all(x.here for x in sources.for_watch(app, w)) else 3600


async def _afterwards(app, store: s.Store, w: s.Watch, now: datetime) -> Next | None:
    """Only the sources of record, only a denial, and only for a day (VOX-WCH-006 item 3). These are no looks for the event: they have
    no row and are not counted. Twice is safe, because a finding and its message are stored once by their keys."""
    record = [x for x in sources.for_watch(app, w) if x.record]
    if w.ended_by != s.BY_EVENT or w.ended_at is None or now >= w.ended_at + AFTERWARDS or not record:
        return None
    known = await store.findings(w.id)
    if any(f.kind == s.DENIED and f.fate == s.TOLD for f in known):
        return None
    found, _ = _new(w, await _ask(app, w, {}, now, FETCH_S, record), known, now)
    judged = await _judged(app, w, found, (), now, JUDGE_S)
    denied = next((f for f in judged if f.kind == s.DENIED), None)
    async with store.transaction() as conn:
        still = await store.get(w.id, conn, lock=True)
        if still is None or still.state != s.DONE:
            return None
        await store.save_findings(conn, w.id, [replace(f, fate=s.TOLD if f is denied else s.ENDED) for f in judged])
        if denied is not None:
            m = Message(lines.TAKEN_BACK, denied)
            await _put(app, conn, w, m, m.key(w), now)
    if denied is not None:
        s.tell_app(w.id, s.DONE)
        replan(app)
        return None
    return Next(_pause_s(app, w), w.next_look)
