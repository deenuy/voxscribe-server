"""The whole staff as one picture, and the actions on it. Every row and every number comes from `read`: the screen, the dots beside the
agents and the spoken answer count nothing themselves.

The counts are about the person's work: what the engine does for itself (type system) and the chief's own post are not in them.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local.agents.roles import agent_roles
from app.local.agents.store import AgentStore
from app.local.ask.personal.store import Agent, Agents
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.heartbeat.beat import beat_of
from app.local.staff import source as src
from app.local.staff import states as st
from app.local.staff.states import Assignment, NotAllowed
from app.local.staff.store import BY_PERSON, Rows

log = logging.getLogger("app.local.staff.board")

TITLE = "Chief of AI Staff"
CLOSED_FOR, MOST_CLOSED = timedelta(days=7), 8
CHIEF = Assignment("vox", "chief", st.ALWAYS_ON, TITLE, st.WATCHING, goal="Gives work to the staff, follows it, notices what is late, and brings you what needs you.", created_by="engine")
ON_DUTY, DEGRADED, OFFLINE = "on_duty", "degraded", "offline"
EXTEND_BY, LONGEST = timedelta(days=30), timedelta(days=366)


@dataclass(frozen=True)
class Board:
    at: datetime
    chief: Assignment
    agents: list[Agent]
    work: list[Assignment]                      # open and lately closed, without the chief's post
    missing: list[str]                          # sources that could not be read just now
    health: str
    health_reason: str                          # a code; empty while on duty
    behind: list[str]                           # who does the steps of a background run, by title

    def open(self, *, system: bool = False) -> list[Assignment]:
        return [a for a in self.work if a.open and (a.type == st.SYSTEM) == system]

    def of(self, state: str) -> list[Assignment]:
        return [a for a in self.open() if a.state == state]

    @property
    def counts(self) -> dict:
        return {"working": len(self.of(st.WORKING)), "needs_you": len(self.of(st.NEEDS_YOU)), "active": len(self.open())}

    @property
    def signature(self) -> tuple:
        """Two boards with the same one look the same, apart from how long ago something was."""
        return (self.health, tuple(self.missing), *((a.id, "" if a.type == st.SYSTEM and not a.trouble else a.state, a.step, a.trouble, a.wake_at if a.type != st.SYSTEM else None, a.expires_at if a.wake_on != "news" else None)
                                                    for a in self.work))


def _health(app, now: datetime, work: list[Assignment], missing: list[str]) -> tuple[str, str]:
    """From the heartbeat, and nothing else is taken for a sign of life."""
    beat = beat_of(app)
    if beat is None or not beat.ok:
        return OFFLINE, "no_heartbeat"
    if beat.last_error_at is not None and beat.last_error.startswith("scheduler:") and (beat.last_tick_at is None or beat.last_error_at > beat.last_tick_at):
        return DEGRADED, "scheduler_failed"
    if missing:
        return DEGRADED, "source_missing"
    if any(a.state_reason == "overdue" for a in work):
        return DEGRADED, "overdue"
    return ON_DUTY, ""


async def read(app) -> Board:
    now = datetime.now(UTC)
    since, rows, work, missing = now - CLOSED_FOR, Rows.for_app(app), [], []
    for kind, source in src.registered(app).items():
        try:
            work += await source.assignments(since)
        except Exception as exc:  # noqa: BLE001 - one that cannot be read costs its own rows, and the board says so
            log.warning("staff: a source was not read kind=%s error=%s", kind, type(exc).__name__)
            missing.append(kind)
    agents, known = await Agents.for_app(app).all(), {a.id for a in work}
    here, chief = {a.id for a in agents}, None
    for id_, row in (await rows.lately(since)).items():
        if row.type == st.ALWAYS_ON:
            chief = row
        elif not row.open and id_ not in known:         # it was cancelled, and its own row is gone with it
            work.append(row)
    work = [a if a.owner_id == st.VOX or a.owner_id in here else a.but(owner_id=st.VOX) for a in work]      # its agent was deleted
    health, why = _health(app, now, work, missing)
    behind = [x.title for x in agent_roles(app).values()] if await AgentStore.for_app(app).enabled() else []
    return Board(now, chief or CHIEF, agents, work, missing, health, why, behind)


# ── what the API gives ───────────────────────────────────────────────────────


def shown(a: Assignment) -> dict:
    return {"id": a.id, "type": a.type, "title": a.title, "goal": a.goal, "state": a.state, "state_reason": a.state_reason, "owner_id": a.owner_id, "doing": a.doing, "step": a.step, "steps": a.steps,
            "next_at": a.wake_at if a.open else None, "wake_on": a.wake_on, "expires_at": a.expires_at if a.open else None, "last_outcome": a.last_outcome or None, "last_at": a.last_at,
            "created_by": a.created_by, "created_at": a.created_at, "closed_at": a.closed_at, "actions": list(a.actions), "trouble": a.trouble,
            "opens": {"screen": a.opens[0], "id": a.opens[1]} if a.opens else None,
            "approvals": [{"id": p.id, "read_back": p.read_back, "args_digest": p.args_digest, "expires_at": p.expires_at, "side_effect": p.side_effect, "confirm": p.confirm, "tainted": p.tainted} for p in a.approvals]}


def _first(a: Assignment) -> tuple:
    """What needs the person, what is wrong, what works, then what comes next."""
    far = datetime.max.replace(tzinfo=UTC)
    return a.state != st.NEEDS_YOU, not a.trouble, a.state != st.WORKING, a.state == st.PAUSED, a.wake_at or a.expires_at or far


def summary(counts: dict, trouble: int) -> str:
    said = [f"{counts['working']} working"] if counts["working"] else []
    said += [f"{counts['needs_you']} {'needs' if counts['needs_you'] == 1 else 'need'} you"] if counts["needs_you"] else []
    said += [f"{trouble} {'needs' if trouble == 1 else 'need'} a look"] if trouble else []
    return ", ".join(said) or "All quiet"


def _state_of(mine: list[Assignment]) -> str:
    states = {a.state for a in mine}
    return st.WORKING if st.WORKING in states else st.NEEDS_YOU if st.NEEDS_YOU in states else "on_watch" if mine else "available"


def view(b: Board) -> dict:
    """The board as GET /v1/staff/board gives it."""
    open_, counts = sorted(b.open(), key=_first), b.counts
    system = b.open(system=True)
    trouble = sum(1 for a in [*open_, *system] if a.trouble and a.state != st.NEEDS_YOU)
    mine = {who: [a for a in open_ if a.owner_id == who] for who in (st.VOX, *(x.id for x in b.agents))}
    now = "Offline" if b.health == OFFLINE else f"Following {counts['working']} at work" if counts["working"] else "Keeping watch"
    return {
        "chief": {"id": b.chief.id, "name": "Vox", "title": TITLE, "health": b.health, "health_reason": b.health_reason, "now": now, "summary": summary(counts, trouble), "since": b.chief.created_at,
                  "assignments": [shown(a) for a in mine[st.VOX]]},
        "counts": counts, "needs_you": [shown(a) for a in open_ if a.state == st.NEEDS_YOU],
        "staff": [{"id": x.id, "name": x.name, "purpose": x.purpose, "shape": x.shape, "colour": x.colour, "avatar": x.avatar or "", "state": _state_of(mine[x.id]), "assignments": [shown(a) for a in mine[x.id]]}
                  for x in b.agents],
        "behind": b.behind, "system": [shown(a) for a in system],
        "recently_closed": [shown(a) for a in sorted((a for a in b.work if not a.open), key=lambda a: a.closed_at, reverse=True)[:MOST_CLOSED]],
        "missing": b.missing, "as_of": b.at}


# ── one piece of work ────────────────────────────────────────────────────────


def _at(app, id_: str) -> tuple[src.Source | None, str]:
    kind, _, source_id = id_.partition(":")
    return src.registered(app).get(kind), source_id


async def _find(app, id_: str) -> Assignment:
    source, rows = _at(app, id_)[0], Rows.for_app(app)
    since = datetime.now(UTC) - CLOSED_FOR
    if id_ == CHIEF.id:
        return await rows.get(id_) or CHIEF
    found = next((a for a in await source.assignments(since) if a.id == id_), None) if source is not None else None
    if found is None and ((row := await rows.get(id_)) is None or row.open):
        raise NotFoundError("there is no such piece of work")
    return found or row


async def detail(app, id_: str) -> dict:
    """The work with its runs and its timeline. The timeline is made from the same runs, so the two cannot differ."""
    a = await _find(app, id_)
    source, source_id = _at(app, id_)
    history = (await source.history(source_id) if source is not None else None) or st.History()
    own = [e for e in await Rows.for_app(app).events(id_) if e.note in (BY_PERSON, "extended", "its_time_is_over") or a.type == st.ALWAYS_ON]
    line = [{"at": e.at, "kind": "state", "state": e.to_state, "from_state": e.from_state, "note": e.note, "run": None} for e in (*own, *history.events)]
    for r in history.runs:
        if r.started_at is not None and r.started_at != r.ended_at:
            line.append({"at": r.started_at, "kind": "started", "state": st.WORKING, "from_state": "", "note": "", "run": r.id})
        if r.ended_at is not None:
            line.append({"at": r.ended_at, "kind": "ended", "state": r.state, "from_state": st.WORKING, "note": r.note or r.outcome, "run": r.id})
    return {"assignment": shown(a), "timeline": sorted(line, key=lambda x: x["at"], reverse=True),
            "runs": [{"id": r.id, "state": r.state, "started_at": r.started_at, "ended_at": r.ended_at, "attempt": r.attempt, "outcome": r.outcome, "error": r.error, "note": r.note} for r in history.runs]}


_REFUSED = {"closed": "this work has ended", "never_closes": "Vox is always on", "always_on": "Vox is always on", "ends_otherwise": "this work does not end that way", "not_from_here": "not while it is as it is now"}


def _to(a: Assignment, action: str) -> str:
    """The state that an action leads to. Which one it waits in after a pause is its source's to say, and none of them is refused."""
    if action == st.RESUME:
        if a.state != st.PAUSED:
            raise ConflictError("it is not paused")
        return st.WATCHING if a.type in (st.WATCH, st.STANDING) else st.SLEEPING
    return {st.PAUSE: st.PAUSED, st.CANCEL: st.CANCELLED, st.RUN_NOW: st.WORKING}.get(action, a.state)


async def act(app, id_: str, action: str, *, days: int | None = None, until: datetime | None = None) -> dict | None:
    """Do it with the control that the source has. The piece of work after it, or None: it is gone with its source, and closed on the board."""
    a, now = await _find(app, id_), datetime.now(UTC)
    source, source_id = _at(app, id_)
    if not a.open:
        raise ConflictError(_REFUSED["closed"])
    try:
        changes = st.check(a.type, a.state, _to(a, action))
    except NotAllowed as exc:
        raise ConflictError(_REFUSED[exc.code]) from None
    if action != st.EXTEND and not changes:
        return shown(a)                         # it is so already: asked twice, done once
    if source is None or action not in a.actions:
        raise ConflictError("this work cannot do that")
    if action == st.EXTEND:
        until = until or max(a.expires_at or now, now) + (timedelta(days=days) if days else EXTEND_BY)
        if until.tzinfo is None or not now < until <= now + LONGEST:
            raise InvalidRequestError("until: a time with its zone, from now and within a year")
    await source.act(source_id, action, until)
    log.info("staff: done kind=%s action=%s", a.source_kind, action)
    after = next((x for x in await source.assignments(now - CLOSED_FOR) if x.id == id_), None)
    if after is None:                           # its row is gone, or the work is so old that its source tells of it no longer
        after = await Rows.for_app(app).get(id_)
        if action == st.CANCEL and (after is None or after.open):
            await Rows.for_app(app).close(a, st.CANCELLED, now, BY_PERSON)
            after = None
    return shown(after) if after is not None else None
