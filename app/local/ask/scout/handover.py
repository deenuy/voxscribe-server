"""A time of the routine that Career Scout looks after: put down for the worker, and waited for (docs/career-scout.md).

The engine waits beside its scheduler and nobody else waits: no turn, no question. What comes back is told by the engine as ever
(ask/routines/research.py once), which tells a time once whatever happens in between.

When the worker is not there, or was there and does not come back, the engine takes the work back in one statement and does it itself, the way
it was done before this agent. The worker then has it no more, and cannot hand in a result.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from app.local import events
from app.local.ask import web
from app.local.ask.routines import places, research, words
from app.local.ask.routines import store as s
from app.local.ask.scout import ID, learning
from app.local.harness import board, spec
from app.local.harness import tasks as t

log = logging.getLogger("app.local.ask.scout.handover")

SPEC = spec.load(Path(__file__).parent / "spec.yaml")
EVENT = "agent.task"
LOOK_S = 1.0
NO_WORKER_S = 120               # nobody took it, and no worker is there: a start of the worker takes a quarter of a minute
BUSY_WORKER_S = 2_700           # nobody took it, and a worker is there with something else
LASTS = timedelta(hours=6)      # after that nobody wants it any more: the routine makes up for no older time either
GONE_S = 600                    # it was begun, and its worker is gone for so long
_LATER = ("search_unavailable", "search_empty", "network_off")         # faults of the search and not of the agent: the time is tried again, as before


def key_of(routine: str, number: int) -> str:
    return f"routine:{routine}:{number}"


def inputs_of(r: s.Routine, seen: frozenset[str], number: int, goal: str = "") -> dict:
    """All that the worker needs, as it stands now: it reads no row of the routine."""
    return {"routine": {"id": r.id, "title": r.title, "task": r.task, "searches": list(r.searches), "about": r.about, "zone": r.zone, "sources": list(r.sources), "template": r.template, "max_items": r.max_items,
                        "delivery": r.delivery, "budget": r.budget}, "seen": sorted(seen), "turn": number, "goal": goal}


async def with_goal(app, r: s.Routine, goal: str) -> s.Routine:
    """The routine with what is looked for this once. The search words are the person's own of a moment ago, by rule and without a model, and none
    from a sentence about themselves. What the routine leaves out, and what it says of the person, holds here too."""
    if not goal:
        return r
    own = research.impersonal(goal) or goal
    if not places.asked(own) and (known := places.asked(research.impersonal(r.task))):
        own = f"{own.rstrip(' .?!')} in {known[0]}"
    kept = [x for x in research.sentences(r.task) if x not in research.impersonal(r.task) or x.lower().startswith(("skip", "exclude", "leave out", "no ", "avoid", "only"))]
    said = web.clean(words.topic(own), await web.names_of(app))
    return replace(r, task=" ".join([f"{own.rstrip(' .?!')}.", *kept]), searches=(said,) if len(said.split()) > 1 else r.searches)


async def hand_over(app, r: s.Routine, seen: frozenset[str], number: int, *, goal: str = "") -> t.Task:
    """Once for each time of the routine: the second call gets the row of the first."""
    asked = await with_goal(app, r, goal)
    return await t.Tasks.for_app(app).put(t.Delegate(str(uuid.uuid4()), ID, goal or r.title, inputs_of(asked, seen, number, goal), deadline=datetime.now(UTC) + LASTS, reply_to={"routine": r.id, "number": number, "thread": r.thread_id}, key=key_of(r.id, number)), SPEC.version)


async def found(app, r: s.Routine, seen: frozenset[str], number: int) -> tuple[s.Routine, research.Looked | None]:
    """(the routine as it was asked for, what the agent found). None instead of finds: the engine looks for itself. Raises research.RunFailed
    when the search did not answer, as the engine's own look does."""
    try:
        store = t.Tasks.for_app(app)
        task = await store.by_key(key_of(r.id, number)) or await hand_over(app, r, seen, number)
        if task.state == t.FAILED:
            await store.again(task.key)
        r = replace(r, task=task.inputs["routine"]["task"], searches=tuple(task.inputs["routine"]["searches"]))
        task = await wait(app, task.id)
    except Exception as exc:  # noqa: BLE001 - whatever is wrong with the agent, the routine works
        log.error("scout: could not be asked, so it is done as before error=%s", type(exc).__name__)
        return r, None
    if task is not None and task.state == t.CANCELLED:
        return r, research.Looked(counts={"cancelled": 1})
    if task is not None and task.state == t.FAILED and task.error in _LATER:
        raise research.RunFailed(task.error)
    if task is None or task.state != t.DONE or not task.result:
        log.warning("scout: no result, so it is done as before state=%s error=%s", task.state if task else None, task.error if task else None)
        return r, None
    more = task.result.get("more") or {}
    return r, research.Looked(list(task.result["items"]), task.result["summary"], {k: v for k, v in (more.get("counts") or {}).items() if isinstance(v, int)}, list(more.get("marks", ())), after=partial(_after, app, task))


async def _after(app, task: t.Task) -> None:
    try:
        await learning.after(app, task)
    except Exception as exc:  # noqa: BLE001 - it is told all the same
        log.warning("scout: nothing was noted about the sources error=%s", type(exc).__name__)


async def wait(app, task: str) -> t.Task | None:
    """Until it has ended, or was taken back. What it does meanwhile goes to the screens as an event of codes and numbers."""
    store, said = t.Tasks.for_app(app), None
    while (now := await store.get(task)) is not None:
        if (now.state, now.step, now.progress) != said:
            said = (now.state, now.step, now.progress)
            events.publish(EVENT, {"taskId": now.id, "agent": now.agent, "state": now.state, "step": now.step, "at": now.progress.get("at"), "of": now.progress.get("of")})
            board.changed(app)
        if not now.open:
            return now
        here = await store.worker()
        if await store.withdraw(task, waited_s=BUSY_WORKER_S if here and here["here"] else NO_WORKER_S, gone_s=GONE_S):
            log.warning("scout: taken back from the worker id=%s worker_here=%s", task, bool(here and here["here"]))
            continue
        await asyncio.sleep(LOOK_S)
    return None


async def drop(app, routine: str, number: int | None = None) -> None:
    """This time of the routine, or with None every one that is open, is not wanted any more."""
    store = t.Tasks.for_app(app)
    for task in await store.lately(ID):
        if task.open and task.reply_to.get("routine") == routine and number in (None, task.reply_to.get("number")):
            await store.cancel(task.id)
