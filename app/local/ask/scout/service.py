"""Career Scout beside the engine: started and stopped with it, who looks after a routine, and a time in the shadow (docs/career-scout.md).

    take(app, routine, True)    from its next time on the agent does this routine, in a conversation of its own. One row, and nothing of the
                                routine is changed, so taking it back (False), or turning the switch off, gives it back to Vox as it was
    shadow(app, routine)        the agent looks once as if it were its last time. The result is kept to be compared and is told to nobody, and
                                nothing counts as seen
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from app.local import events, tenancy
from app.local.ask import scout
from app.local.ask.live import Answers
from app.local.ask.personal.store import Agents
from app.local.ask.routines import service as routines
from app.local.ask.routines import store as s
from app.local.ask.scout import ID, handover, learning
from app.local.ask.scout import profile as p
from app.local.harness import board
from app.local.harness import tasks as t
from app.local.harness.presence import Beacon
from app.local.voice import replying

log = logging.getLogger("app.local.ask.scout.service")

NOT_IT = "only a routine that researches can be looked after by an agent"


def busy(app) -> bool:
    """Whether somebody is talking with Vox or waits for an answer, from what the engine holds in memory anyway."""
    if replying.reply_in_progress(app) or Answers.of(app).busy():
        return True
    sessions = getattr(app.state, "client_sessions", None)
    return sessions is not None and any(x.turn is not None and x.turn.done is None for x in list(sessions._open.values()))


async def _agent_id(app) -> str | None:
    agent = await Agents.for_app(app).of_preset(ID)
    return agent.id if agent else None


async def start(app) -> None:
    if not scout.on(app):
        return
    app.state.scout_beacon = Beacon(app, lambda: busy(app))
    app.state.scout_beacon.start()
    board.register(app, "scout", ID, lambda: _agent_id(app))
    if not getattr(app.state.store.pool, "enforced", False):       # with sign-in each person gets it when their agents are first read
        await Agents.for_app(app).all()
    log.info("scout: started version=%d", handover.SPEC.version)


async def stop(app) -> None:
    if (beacon := getattr(app.state, "scout_beacon", None)) is not None:
        await beacon.stop()


async def take(app, routine: str, owned: bool) -> s.Routine | None:
    """One statement: before it one path tells, and after it the other. A time that is under way ends the way it was begun."""
    store = s.Store.for_app(app)
    r = await store.get(routine)
    if r is None:
        return None
    if owned:
        if r.kind != s.RESEARCH:
            raise ValueError(NOT_IT)
        await Agents.for_app(app).all()          # it is there from the first time on that anybody reads the agents
        await p.Profiles.for_app(app).first(r.task, r.searches)
        await store._all("INSERT INTO routine_owners (routine_id, tenant, agent, thread_id) VALUES (%s, %s, %s, %s) ON CONFLICT (routine_id) DO NOTHING", (routine, tenancy.current_tenant(), ID, str(uuid.uuid4())))
    else:
        await store._all("DELETE FROM routine_owners WHERE routine_id = %s", (routine,))
    r = await store.get(routine)
    events.publish(routines.CHANGED, {"routineId": routine, "state": r.state})
    log.info("scout: looks after id=%s owned=%s", routine, owned)
    return r


async def shadow(app, routine: str) -> t.Task | None:
    """What it would have found in the place of the routine's last time that found something: with what had been seen before that."""
    store = s.Store.for_app(app)
    r = await store.get(routine)
    if r is None:
        return None
    last = next((x for x in await store.history(r.id) if x["outcome"] == s.NEW), None)
    rows = await store._all("SELECT key FROM routine_seen WHERE routine_id = %s AND (%s::timestamptz IS NULL OR at < %s)", (r.id, last["started_at"] if last else None, last["started_at"] if last else None))
    number = last["number"] if last else 0
    ident = str(uuid.uuid4())
    made = await t.Tasks.for_app(app).put(t.Delegate(ident, ID, r.title, {**handover.inputs_of(r, frozenset(x["key"] for x in rows), number), "against": number}, deadline=datetime.now(UTC) + handover.LASTS, key=f"shadow:{ident}", shadow=True), handover.SPEC.version)
    board.changed(app)
    return made


async def told(app) -> dict:
    """All that its page shows: what it learned, where from, and how its worker stands."""
    profiles, tasks = p.Profiles.for_app(app), t.Tasks.for_app(app)
    agent, worker = await Agents.for_app(app).of_preset(ID), await tasks.worker()
    return {"agent": agent, "worker": worker, "routines": [r for r in await s.Store.for_app(app).all() if r.owner is not None], "profiles": await profiles.all(),
            "sources": await learning._rows(app, "SELECT source, found, kept, saved FROM source_stats ORDER BY kept DESC, source"),
            "companies": await learning._rows(app, "SELECT company, ats, board_url, notes, last_checked, yield AS brought FROM company_watch ORDER BY last_checked DESC NULLS LAST LIMIT 50"),
            "signals": (await learning._rows(app, "SELECT count(*) AS n FROM scout_feedback WHERE used_in IS NULL"))[0]["n"], "tasks": await tasks.lately(ID, 10)}
