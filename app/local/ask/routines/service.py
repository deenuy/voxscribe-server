"""What is done with a routine, and the work of one time (VOX-GOL-005).

The row is the truth and the timing is a copy (responsibilities/timing.py): each step writes the row first, and `Keeper` puts back at a
start what a stop between the two left out. The next time is stored before the work of this one begins, so a failure ends no rhythm.

A routine that researches (research.py) takes minutes, longer than the timing holds a row. Its work runs beside the scheduler: the timing
asks each minute whether it ended, and the number goes on only then. After a stop the same number is begun again, three times at most.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from math import ceil

from app.local import cause, events, tenancy
from app.local.ask import scout
from app.local.ask.routines import research
from app.local.ask.routines import store as s
from app.local.ask.store import AskStore
from app.local.context import device_zone
from app.local.errors import ConflictError, NotFoundError
from app.local.outbox import store as o
from app.local.responsibilities.timing import LeasedTiming, Next
from app.local.tools.network import network_decision, product_mode

log = logging.getLogger("app.local.ask.routines.service")

LEASE = timedelta(seconds=300)          # an answer of Ask has 180 seconds and a wait for the voice
AGAIN_S, TRIES_FOR = 15 * 60, timedelta(hours=2)     # one that failed is tried again, for so long
LATE = timedelta(hours=6)               # one that was missed by more is not made up for (VOX-AGT-012 item 4)
SHOWN_FOR = timedelta(days=2)
CHANGED = "routine.changed"
FULL = "full"
POLL_S = 60                             # how often the timing asks whether research has ended
INTERRUPTED = "interrupted"             # the error of a time that a stop of the engine cut off and that is not begun again


def now_of(app) -> datetime:
    return getattr(app.state, "routine_clock", None) or datetime.now(UTC)


def timing(app) -> LeasedTiming:
    found = getattr(app.state, "routine_timing", None)
    if found is None:
        found = app.state.routine_timing = LeasedTiming(app, partial(work, app), table="routine_alarms", lease=LEASE, at_once=1)
    return found


async def tell(app, routine: str) -> None:
    """Something of a routine's finds changed: the screens read it again."""
    if (r := await store_of(app).get(routine)) is not None:
        _tell(routine, r.state)


def _tell(routine: str, state: str) -> None:
    events.publish(CHANGED, {"routineId": routine, "state": state})


async def _set_time(app, r: s.Routine) -> None:
    if r.state == s.ACTIVE and r.next_at is not None:
        await timing(app).wake(r.id, max(0, ceil((r.next_at - now_of(app)).total_seconds())), r.next_number)
    else:
        await timing(app).drop(r.id)


async def begin(app, plan: dict, thread: str) -> tuple[s.Routine | None, str]:
    """(the routine, "new" or "already"), or (None, why not). Called with the plan of a card that the person said yes to, and by nothing else."""
    store, now = s.Store.for_app(app), now_of(app)
    if (same := await store.named(plan["title"])) is not None:
        return same, "already"
    if await store.active() >= s.MOST:
        return None, FULL
    r = s.Routine(id=str(uuid.uuid4()), title=plan["title"], task=plan["task"], searches=tuple(plan["searches"]), about=plan.get("about", ""),
                  days=tuple(plan["days"]), at_minute=plan["at_minute"], zone=device_zone(app.state.settings), thread_id=thread, state=s.ACTIVE,
                  next_number=1, next_at=None, created_at=now)
    if research.on(app) and research.JOBS.search(f"{r.title} {r.task}"):       # postings are opened and checked one by one
        r = replace(r, kind=s.RESEARCH, sources=research.SOURCES)
    r = s.Routine(**{**r.__dict__, "next_at": r.after(now)})
    if not await store.add(r, now):
        return await store.named(plan["title"]), "already"
    await _set_time(app, r)
    _tell(r.id, r.state)
    log.info("routine: begun id=%s days=%d", r.id, len(r.days))
    return r, "new"


async def create(app, **values) -> s.Routine | str:
    """A routine that researches, as the person set it out themselves (POST /v1/routines). FULL, or "already" for a name that is taken.
    `values`: title, task, searches, days, at_minute, zone, sources, template, max_items, dedupe, quiet_if_empty, delivery, budget."""
    store, now = s.Store.for_app(app), now_of(app)
    if await store.named(values["title"]) is not None:
        return "already"
    if await store.active() >= s.MOST:
        return FULL
    r = s.Routine(id=str(uuid.uuid4()), about="", thread_id=str(uuid.uuid4()), state=s.ACTIVE, next_number=1, next_at=None, created_at=now, kind=s.RESEARCH, **values)
    r = replace(r, next_at=r.after(now))
    if not await store.add(r, now):
        return "already"
    await _set_time(app, r)
    _tell(r.id, r.state)
    log.info("routine: created id=%s days=%d sources=%d", r.id, len(r.days), len(r.sources))
    return r


async def change(app, routine: str, *, active: bool | None = None, **values) -> s.Routine | None | str:
    """`values`: title, task, searches, about, days, at_minute, and of one that researches also zone, sources, template, max_items, dedupe,
    quiet_if_empty, delivery, budget. FULL when one more cannot be active."""
    store, now = s.Store.for_app(app), now_of(app)
    r = await store.get(routine)
    if r is None:
        return None
    if active and r.state == s.PAUSED and await store.active() >= s.MOST:
        return FULL
    if active is not None:
        values["state"] = s.ACTIVE if active else s.PAUSED
    after = s.Routine(**{**r.__dict__, **values})
    values["next_at"] = after.after(now) if after.state == s.ACTIVE else None
    changed = await store.set(routine, now, **values)
    if changed is not None:
        await _set_time(app, changed)
        _tell(changed.id, changed.state)
    return changed


async def remove(app, routine: str) -> bool:
    """Gone with its history and what it has seen. What it put into conversations stays, as answers of theirs."""
    for key, task in list(_under_way(app).items()):
        if key[1] == routine:
            task.cancel()
    await timing(app).drop(routine)
    await _drop_work(app, routine)
    gone = await s.Store.for_app(app).remove(routine)
    if gone:
        _tell(routine, "deleted")
    return gone


async def _drop_work(app, routine: str, number: int | None = None) -> None:
    """What an agent still does for this routine, or for this time of it, is not wanted any more."""
    if scout.on(app):
        from app.local.ask.scout import handover  # lazy: the agent uses this module's research

        await handover.drop(app, routine, number)


async def mark(app, routine: str, run: str, key: str, what: str) -> bool:
    """The person said of a find "save it" or "skip that", or takes it back. The agent that found it learns from that. False: no such find."""
    done = await store_of(app).mark(run, key, what, now_of(app))
    if done and scout.on(app) and (r := await store_of(app).get(routine)) is not None and r.owner is not None:
        from app.local.ask.scout import learning  # lazy, as above

        await learning.marked(app, key, what)
    return done


# ── one time ─────────────────────────────────────────────────────────────────


async def work(app, routine: str, number: int) -> Next | None:
    """The work of the time `number`, and when the next one is. Called twice for one number it is done once."""
    store, now = s.Store.for_app(app), now_of(app)
    r = await store.get(routine)
    if r is None or r.state != s.ACTIVE or product_mode(app) != "personal":
        return None
    if number < r.next_number:                  # done; only its next time was not written into the alarm
        return Next(max(0, ceil(((r.next_at or now) - now).total_seconds())), r.next_number)
    if r.kind == s.RESEARCH:
        return await _research(app, r, number)
    due, after = r.next_at or now, r.after(max(now, r.next_at or now))
    await store.set(r.id, now, next_number=number + 1, next_at=after)
    if now - due > LATE:
        log.info("routine: missed id=%s number=%d", r.id, number)
        await store.begin(r.id, number, due, now)
        await store.end(r.id, number, now, s.FAILED)
    elif await store.begin(r.id, number, due, now) and not await _do(app, r, number, again=now - due < TRIES_FOR):
        await store.set(r.id, now_of(app), next_number=number, next_at=due)      # the same time once more
        return Next(AGAIN_S, number)
    return Next(max(0, ceil((after - now_of(app)).total_seconds())), number + 1)


# ── one time of a routine that researches ────────────────────────────────────


def _under_way(app) -> dict[tuple[str | None, str, int], asyncio.Task]:
    """The research that runs now: (whose, routine, number). In memory only: after a stop the row says that it did not end."""
    found = getattr(app.state, "routine_research", None)
    if found is None:
        found = app.state.routine_research = {}
    return found


def working(app, routine: str) -> bool:
    return any(key[:2] == (tenancy.current_tenant(), routine) and not task.done() for key, task in _under_way(app).items())


async def forget(app, tenant: str | None) -> None:
    """Their data is erased: what runs for them is stopped first."""
    mine = [task for key, task in _under_way(app).items() if key[0] == tenant and not task.done()]
    for task in mine:
        task.cancel()
    await asyncio.gather(*mine, return_exceptions=True)


async def _onward(app, r: s.Routine, number: int, due: datetime) -> Next:
    """This time is over: the number after it, at the routine's next time."""
    now = now_of(app)
    after = r.after(max(now, due))
    await store_of(app).set(r.id, now, next_number=number + 1, next_at=after)
    return Next(max(0, ceil((after - now).total_seconds())), number + 1)


def store_of(app) -> s.Store:
    return s.Store.for_app(app)


async def _research(app, r: s.Routine, number: int) -> Next | None:
    """Begin the time `number`, or say that it still runs. Asked again each minute until it has ended."""
    key, now, due = (tenancy.current_tenant(), r.id, number), now_of(app), r.next_at or now_of(app)
    if (task := _under_way(app).get(key)) is not None and not task.done():
        return Next(POLL_S, number)
    if not research.on(app):                    # switched off: its rhythm goes on, and nothing is looked for
        return await _onward(app, r, number, due)
    began = await store_of(app).try_once(r.id, number, due, now)
    if began is None:                           # it ended, and only the number was not written
        return await _onward(app, r, number, due)
    if now - due > LATE or began[1] > research.MOST_TRIES and r.owner is None:       # an agent's work goes on beside a stop of the engine, and counts its own tries
        log.info("routine: not done id=%s number=%d tries=%d", r.id, number, began[1])
        await research.gave_up(app, r, number, "missed" if now - due > LATE else "cut_off")
        _tell(r.id, r.state)
        return await _onward(app, r, number, due)
    _start(app, key, _research_time(app, r, number, began[0], due, began[1]))
    _tell(r.id, r.state)                        # it works now
    return Next(POLL_S, number)


def _start(app, key: tuple, work: Awaitable[None]) -> None:
    """Beside the scheduler, in the scope of the person it is for. Kept, so that it is not collected while it runs."""
    task = asyncio.get_running_loop().create_task(work, name="routine-research")
    _under_way(app)[key] = task
    task.add_done_callback(lambda done: _under_way(app).pop(key, None) if _under_way(app).get(key) is done else None)


async def _research_time(app, r: s.Routine, number: int, run: str, due: datetime, tries: int, *, manual: bool = False) -> None:
    lock = getattr(app.state, "routine_one_at_a_time", None)
    if lock is None:
        lock = app.state.routine_one_at_a_time = asyncio.Lock()
    code = "failed"
    try:
        async with lock:                        # one local model, one page at a time
            with cause.because(cause.ROUTINE, r.id):
                done = await research.once(app, r, number, run, manual=manual)
    except asyncio.CancelledError:
        raise                                   # its row has no end: it is begun again
    except Exception as exc:  # noqa: BLE001 - its rhythm goes on; the history says that this one failed
        log.warning("routine: a time failed id=%s number=%d error=%s", r.id, number, type(exc).__name__)
        done, code = False, type(exc).__name__
    store = store_of(app)
    if not done and not manual and tries < research.MOST_TRIES and now_of(app) - due < TRIES_FOR:
        if code != "failed":                    # else the work itself noted why
            await store.note(r.id, number, error=code)
        await timing(app).wake(r.id, AGAIN_S, number)       # the same time once more
        _tell(r.id, r.state)
        return
    if not done:
        await _drop_work(app, r.id, number)
        await research.gave_up(app, r, number, (await store.run(r.id, number) or {}).get("error") or code, manual=manual)
    now_is = await store.get(r.id)
    if not manual and now_is is not None and now_is.next_number == number:
        then = await _onward(app, now_is, number, due)
        if now_is.state == s.ACTIVE:
            await timing(app).wake(r.id, then.after_s, then.number)
    _tell(r.id, now_is.state if now_is is not None else "deleted")


async def research_now(app, routine: str, *, announce: bool = False, goal: str = "") -> int:
    """Because the person asked for it (POST /v1/routines/{id}/run): the number of the time that was begun. It is told in its conversation
    and in the list, without a banner; with `announce` Vox also says aloud that it is in. It replaces a time of today that failed and waits
    to be tried again. `goal`: what is looked for this once instead, by the agent that looks after the routine."""
    store, now = store_of(app), now_of(app)
    r = await store.get(routine)
    if r is None:
        raise NotFoundError("there is no routine with that id")
    if r.kind != s.RESEARCH or not research.on(app):
        raise ConflictError("this routine is run from its conversation in Ask")
    if working(app, r.id):
        raise ConflictError("it is working now")
    number = r.next_number
    then = None if r.state != s.ACTIVE else r.next_at if r.next_at is not None and r.next_at > now else r.after(now)
    began = await store.try_once(r.id, number, now, now, manual=True, announce=announce)
    changed = await store.set(r.id, now, next_number=number + 1, next_at=then)
    if changed is not None:
        await _set_time(app, changed)
    if began is not None:
        if goal and r.owner is not None:
            from app.local.ask.scout import handover  # lazy, as above

            await handover.hand_over(app, r, await store.seen(r.id) if r.dedupe else frozenset(), number, goal=goal)       # its row holds the goal, also after a stop
        _start(app, (tenancy.current_tenant(), r.id, number), _research_time(app, r, number, began[0], now, research.MOST_TRIES, manual=True))
    _tell(r.id, r.state)
    return number


async def seen(app, routine: str, number: int | None = None) -> bool:
    """The person opened what it found, anywhere: it is read everywhere. Its notifications are settled with it."""
    store, now = store_of(app), now_of(app)
    r = await store.get(routine)
    if r is None:
        return False
    if await store.see(routine, number, now):
        box = o.Outbox.for_app(app)
        for notice in await box.all_about(routine):
            if notice.kind == o.ROUTINE and notice.state != o.SEEN:
                await box.receipt(notice.id, o.LIST, o.SEEN, now)
        _tell(routine, r.state)
    return True


async def run_now(app, routine: str, emit: Callable[[dict], None], question) -> dict | None:
    """Because the person asked for it. It takes a number of its own and changes no time."""
    store, now = s.Store.for_app(app), now_of(app)
    r = await store.get(routine)
    if r is None:
        raise NotFoundError("this routine is not there any more")
    await store.set(r.id, now, next_number=r.next_number + 1)
    if r.state == s.ACTIVE and r.next_at is not None:
        await timing(app).wake(r.id, max(0, ceil((r.next_at - now).total_seconds())), r.next_number + 1)
    await store.begin(r.id, r.next_number, now, now)
    return await _do(app, r, r.next_number, emit=emit, question=question)


async def _do(app, r: s.Routine, number: int, *, emit: Callable[[dict], None] | None = None, question=None, again: bool = False) -> dict | None:
    """What it found, or None when it did not work. `again`: it is tried once more, so this try is not the end of this time."""
    from app.local.ask import graph  # lazy: Ask begins routines, and a routine is a question of Ask

    store = s.Store.for_app(app)
    if question is None and not (await network_decision(app)).allowed:
        await store.end(r.id, number, now_of(app), s.NETWORK_OFF)
        return {"outcome": s.NETWORK_OFF}      # told in its history, and not tried again before its next time
    seen = await store.seen(r.id)
    _tell(r.id, r.state)                        # it works now
    asked = graph.Question(r.title, r.thread_id, routine=r, seen=seen, **({"id": question.id} if question else {}))
    try:
        result = await graph.ask(app, asked, emit or (lambda _: None))
    except asyncio.CancelledError:
        await store.end(r.id, number, now_of(app), s.FAILED)
        raise
    except Exception as exc:  # noqa: BLE001 - its rhythm goes on; the history says that this one failed
        log.warning("routine: a time failed id=%s number=%d error=%s", r.id, number, type(exc).__name__)
        if not again:
            await store.end(r.id, number, now_of(app), s.FAILED)
        if question is not None:
            raise                               # the person waits for it, and is told
        return None
    pages = [x for x in result["sources"] if x["kind"] == "web"]
    shown = [x for x in pages if x["cited"]]
    failed = bool(result["notices"]) and not pages
    if failed and again:
        await AskStore(app.state.store.pool).drop(result["id"])     # an answer that only says "not this time" is not left in the conversation
        return None
    outcome = s.FAILED if failed else s.NEW if shown else s.NOTHING_NEW
    await store.saw(r.id, [x["ref"]["seen"] for x in pages], now_of(app))      # looked at and left out is not looked at again
    await store.end(r.id, number, now_of(app), outcome, found=len({x["ref"]["seen"] for x in pages}), shown=len({x["ref"]["seen"] for x in shown}), run=result["id"])
    if result["threadId"] != r.thread_id:       # the conversation was deleted, and this is a new one
        await store.set(r.id, now_of(app), thread_id=result["threadId"])
    if question is None:
        await _notify(app, r, number, len({x["ref"]["seen"] for x in shown}), failed)
    _tell(r.id, r.state)
    log.info("routine: done id=%s number=%d outcome=%s", r.id, number, outcome)
    return result


async def _notify(app, r: s.Routine, number: int, shown: int, failed: bool) -> None:
    if failed:
        return                                  # the history has it, and nobody is called for nothing
    now, box = now_of(app), o.Outbox.for_app(app)
    text = f"{r.title}. {f'{shown} new.' if shown else 'Nothing new today.'}"
    notice, new = await box.put(key=f"routine:{r.id}:{number}", kind=o.ROUTINE, ref=r.id, now=now, about_at=now, until_at=now + SHOWN_FOR, text=text)
    if new and notice is not None and shown:    # with nothing new it is only in the list
        await box.ask_banner(notice, now)


class Keeper:
    """Once for each tenant after a start: every active routine has its time (AlsoDue)."""

    def __init__(self, app) -> None:
        self._app, self._done = app, set()

    async def next_at(self) -> datetime | None:
        return None

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if (tenant := tenancy.current_tenant()) in self._done or product_mode(self._app) != "personal":
            return None
        self._done.add(tenant)
        return self._put_back

    async def _put_back(self) -> None:
        known = await timing(self._app).known()
        for r in await s.Store.for_app(self._app).all():
            if r.state == s.ACTIVE and r.id not in known:
                await _set_time(self._app, r)
                log.info("routine: its time was put back id=%s", r.id)
        await take_up(self._app)


async def take_up(app) -> None:
    """After a start of the engine: a time of research without an end was cut off by the stop. The newest such time of a routine is begun
    again, once, also one that the person had started, unless a later time of the routine has ended since. It goes on where it was: what
    it had kept is only told, and nothing is told twice (research.once). Every other one gets its end: it was interrupted."""
    store, met = store_of(app), set()
    for x in await store.unended():             # of each routine the newest first
        key, newest = (tenancy.current_tenant(), x["routine"], x["number"]), x["routine"] not in met
        met.add(x["routine"])
        if (task := _under_way(app).get(key)) is not None and not task.done():
            continue
        r = await store.get(x["routine"])
        again = newest and not x["overtaken"] and r is not None and (x["attempts"] < 2 or r.owner is not None) and research.on(app)
        if again and not x["manual"] and r.state == s.ACTIVE and x["number"] == r.next_number:
            log.info("routine: cut off, its alarm begins it again id=%s number=%d", x["routine"], x["number"])
            continue                            # work() is asked for it within the minute, and begins it (_research)
        if again and x["manual"] and (began := await store.try_once(r.id, x["number"], x["due_at"], now_of(app), manual=True)) is not None:
            _start(app, key, _research_time(app, r, x["number"], began[0], x["due_at"], research.MOST_TRIES, manual=True))
            log.info("routine: cut off, begun again id=%s number=%d", x["routine"], x["number"])
            continue
        if r is not None and newest and not x["overtaken"]:
            await research.gave_up(app, r, x["number"], INTERRUPTED, manual=x["manual"] or x["number"] != r.next_number)
        else:                                   # an old one, beside a later time that ended: its end, and no word about it
            await store.note(x["routine"], x["number"], error=INTERRUPTED)
            await store.end(x["routine"], x["number"], now_of(app), s.FAILED)
        log.info("routine: cut off, ended as interrupted id=%s number=%d", x["routine"], x["number"])
        _tell(x["routine"], r.state if r is not None else "deleted")
