"""What a turn may ask of background runs (VOX-AGT-001 items 2 to 4, VOX-TLS-009 item 1).

    hand_over(app, request, ...)    start a run, or say why not. None: runs are not for this session, and
                                    the delegate lane does what it always did
    asks_for_run(request)           a rule says these words are a run's work, before any model reads them
    cancel_newest(app)              "cancel that"
    waiting(app)                    "what did you find?"
    forget(app)                     the device now serves another person

Only a request that is background work, or words about it, reaches the database here. A turn that
starts no run calls no role's model and opens no tool server.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local.agents import delivery, readiness, rules
from app.local.agents import records as r
from app.local.agents.evaluation import role_may_choose
from app.local.agents.library import recent
from app.local.agents.library.steps import ELSEWHERE
from app.local.agents.port import agent_runner
from app.local.agents.roles import COORDINATOR, agent_roles
from app.local.agents.state import RunState
from app.local.agents.store import AgentStore
from app.local.gate import find_action_claim
from app.local.tools import runtime
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext

log = logging.getLogger("app.local.agents.turns")

OFF_LINE = "That is background work, and it is turned off. You can turn it on under Agents."
STILL_MEANT = timedelta(hours=1)
QUEUE_FULL_LINE = "I already have three things waiting. Ask me again when one of them is done."
MAX_REQUEST_CHARS = 2_000


@dataclass(frozen=True)
class Taken:
    """`run_id` of the run that was started, or the scripted line that says why none was."""

    run_id: str | None = None
    line: str | None = None


def asks_for_run(request: str) -> bool:
    """More than one sum in a row, or the person's library. One sum is a tool of the turn itself. Inside a
    conversation the library's last answer counts: "who wrote it" is a question for it only just after one."""
    plan = rules.plan(request, recent=recent.here())
    return plan is not None and (plan.kind == rules.LIBRARY or len(plan.calls) > 1)


async def runs_here(app) -> bool:
    return (product_mode(app) == "personal" and agent_runner(app).unavailable_reason is None
            and await AgentStore.for_app(app).enabled())


async def hand_over(app, request: str, *, session_id: str | None, turn_id: str | None,
                    said: str | None = None, about: str | None = None) -> Taken | None:
    """`said` is the person's own words when `request` may be the reply model's wording of them. What
    the model wrote may not ask for a change that the person's words do not ask for.
    `about` is the tool whose page the words were typed on: it answers, or nothing does."""
    if not await runs_here(app):
        return Taken(line=OFF_LINE) if about is not None else None
    if said and rules.asks_change(request) and not rules.asks_change(said):
        request = said
    request = request.strip()[:MAX_REQUEST_CHARS]
    plan = rules.plan(request, search=not await role_may_choose(app, agent_roles(app)["researcher"]), recent=recent.here(), about=about)
    if plan is not None and plan.calls:
        # Refused here, the person hears why at once and nothing is started (VOX-TLS-003).
        refused = await runtime.preflight(app, plan.calls[0].tool, CallContext(session_id=session_id, turn_id=turn_id))
        # A named book is looked for on the web when there is no library to look in (library/desk.py).
        if refused is not None and (about is not None or plan.ask is None or plan.ask.kind not in ELSEWHERE):
            return Taken(line=refused.line)
    # A sum and a question about books need no model: without one, a passage is given in the book's own words.
    if (plan is None or plan.kind == rules.WEB) and await readiness.problem(app) is not None:
        return Taken(line=delivery.NO_MODEL_LINE)
    try:
        begins = RunState(next=COORDINATOR, agent=COORDINATOR, task=request, about=about) if about is not None else None
        run = await AgentStore.for_app(app).create_run(request, origin_kind="turn", session_id=session_id,
                                                       turn_id=turn_id, state=begins)
    except r.NotAllowed as exc:
        return Taken(line=QUEUE_FULL_LINE) if exc.code == "queue_full" else None
    if plan is not None and plan.kind == rules.LIBRARY:
        recent.asked(session_id)
    agent_runner(app).notify(run.id)
    return Taken(run_id=run.id)


async def cancel_newest(app) -> bool:
    """Cancel the newest open run. False when there was none."""
    if not await runs_here(app):
        return False
    store = AgentStore.for_app(app)
    for run in reversed(await store.open_runs()):
        try:
            await store.move_run(run.id, r.CANCELLED)
        except r.NotAllowed:            # it ended at this moment
            continue
        agent_runner(app).notify(run.id)
        return True
    return False


@dataclass(frozen=True)
class Waiting:
    """`sentences`: the newest result nobody has been given, gated, and now given. `working_on`: the
    request of a run still at work."""

    sentences: tuple[str, ...] = ()
    working_on: str | None = None
    decision: bool = False          # the newest open run waits for the person's yes


async def waiting(app, session_id: str | None = None) -> Waiting:
    """For "did you find it?". "It" is what was asked in this conversation, or a short while ago: an older result stays on the Runs screen
    and is not read out as the answer to something else. Without a conversation it is the newest that nobody was given."""
    if not await runs_here(app):
        return Waiting()
    store, since = AgentStore.for_app(app), datetime.now(UTC) - STILL_MEANT
    for run in await store.runs(state=r.FINISHED, limit=5):
        if session_id is not None and run.session_id != session_id and run.finished_at is not None and run.finished_at < since:
            continue
        given = await delivery.result(app, run)
        if given.first:
            # The turn's own gate has no receipt of a run and would call a true claim false.
            lines = [delivery.READY_LINE if find_action_claim(s.text) else s.text for s in given.sentences]
            return Waiting(sentences=(delivery.lead(run), *dict.fromkeys(lines)))
    open_runs = await store.open_runs()
    if not open_runs:
        return Waiting()
    return Waiting(working_on=open_runs[-1].request, decision=open_runs[-1].state == r.WAITING_APPROVAL)


async def forget(app) -> None:
    """Cancel the open runs that turns started. Called in the scope of the person they belong to."""
    recent.forget()
    if product_mode(app) != "personal" or agent_runner(app).unavailable_reason is not None:
        return
    store = AgentStore.for_app(app)
    for run in await store.open_runs():
        if run.origin_kind == "turn":
            try:
                await store.move_run(run.id, r.CANCELLED)
            except r.NotAllowed:
                continue
            agent_runner(app).notify(run.id)
