"""The run lane: the engine service that executes runs (VOX-AGT-001, VOX-AGT-009).

One worker per tenant, so one run at a time; what waits is in the database, at most three. The rows
are the whole truth. A worker is woken by notify() (something about a run, a role or the switch
changed) and by the keeper, once a minute; it takes the next piece of work until there is none:

  1. a run that is `running` though nobody works on it: the engine stopped in the middle. It goes on
     from its last saved step, and the time the engine was away counts against its limit
  2. a run whose proposal has been decided, or whose paused role is at work again
  3. the oldest queued run

A cancelled run, and one whose role was paused, stops at once when a model is being waited for, and
otherwise before its next step. A run that waits holds no task, no model call, no tool server session
and no database connection: only its rows.

Nothing here runs in a turn. With no run there is one short query a minute.
Logs carry run identifiers, states and codes.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from app.local import tenancy
from app.local.agents import delivery
from app.local.agents import records as r
from app.local.agents import state as s
from app.local.agents.budgets import Limits
from app.local.agents.library import recent
from app.local.agents.models import LocalModel, RoleModel
from app.local.agents.port import trace_run
from app.local.agents.roles import COORDINATOR, agent_roles
from app.local.agents.saved import SavedStates
from app.local.agents.store import AgentStore
from app.local.agents.team import Interrupted, Team
from app.local.observability import trace as traces
from app.local.voice.replying import reply_in_progress

log = logging.getLogger("app.local.agents.lane")

KEEPER_S = 60.0
QUIET_POLL_S = 0.05
MAX_RETURNS = 20                # how often in a row one run may be picked up again
NOT_INSTALLED = "The part that runs background work is not installed on this engine."


class _Worker:
    def __init__(self) -> None:
        self.task: asyncio.Task | None = None
        self.again = True               # something changed since it last looked
        self.steps: asyncio.Task | None = None
        self.team: Team | None = None
        self.run_id: str | None = None


def _scope(tenant: str | None):
    return tenancy.tenant_scope(tenant) if tenant else contextlib.nullcontext()


class RunLane:
    def __init__(self, app, limits: Limits, *, model: RoleModel | None = None) -> None:
        from app.local.agents import graph  # here, so an engine without the library still starts

        self._graph = graph
        self._app, self.limits = app, limits
        self._model = model or LocalModel(app.state.settings)
        self._workers: dict[str | None, _Worker] = {}
        self._others: dict[asyncio.Task, str | None] = {}       # deliveries and checks -> tenant
        self._erasing: set[str | None] = set()
        self._keeper: asyncio.Task | None = None
        self._stopping = False
        # The most steps the limits can add up to: a role's step, its tool and the way back.
        self._max_steps = 3 * (limits.handoffs + limits.model_calls + limits.tool_calls) + 20

    unavailable_reason: str | None = None

    # ── lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._keeper is None:
            self._keeper = asyncio.create_task(self._keep(), name="run-keeper", context=contextvars.Context())

    async def stop(self) -> None:
        """Stop working. What was under way is `running` in its row and goes on at the next start."""
        self._stopping = True
        await _end([self._keeper, *(w.task for w in self._workers.values()), *self._others])

    @asynccontextmanager
    async def erasing(self, tenant: str | None):
        """Hold the lane while `tenant`'s data is erased, so nothing of theirs is written after it."""
        self._erasing.add(tenant)
        try:
            worker = self._workers.get(tenant)
            await _end([worker.task if worker else None, *(t for t, owner in self._others.items() if owner == tenant)])
            with _scope(tenant):
                recent.forget()
            yield
        finally:
            self._erasing.discard(tenant)

    async def settle(self) -> None:
        """Wait until no worker and no delivery is at work (tests)."""
        while busy := [t for t in (*(w.task for w in self._workers.values()), *self._others) if t and not t.done()]:
            await asyncio.wait(busy)

    # ── waking ───────────────────────────────────────────────────────────────

    def notify(self, run_id: str | None) -> None:
        self._wake(tenancy.current_tenant())

    def _wake(self, tenant: str | None) -> None:
        if self._stopping or tenant in self._erasing:
            return
        worker = self._workers.setdefault(tenant, _Worker())
        worker.again = True
        if worker.task is None or worker.task.done():
            worker.task = asyncio.create_task(self._work(worker, tenant), name="run-worker",
                                              context=contextvars.Context())
        elif worker.steps is not None:
            self._spawn(self._interrupt(worker, tenant), tenant, "run-check")

    def _spawn(self, work, tenant: str | None, name: str) -> None:
        # A context of its own: the caller may be inside a voice session or another tenant's request.
        task = asyncio.create_task(work, name=name, context=contextvars.Context())
        self._others[task] = tenant
        task.add_done_callback(self._ended)

    def _ended(self, task: asyncio.Task) -> None:
        self._others.pop(task, None)
        if not task.cancelled() and task.exception() is not None:
            log.error("runs: %s failed error=%s", task.get_name(), type(task.exception()).__name__)

    async def _keep(self) -> None:
        while True:
            try:
                for tenant in await self._tenants():
                    if tenant in self._erasing:
                        continue
                    with _scope(tenant):
                        await self._store().expire_proposals()
                        await self._saved().purge()
                        if await self._store().open_runs():
                            self._wake(tenant)
            except Exception as exc:  # noqa: BLE001 - tried again in a minute
                log.warning("runs: the keeper's pass failed error=%s", type(exc).__name__)
            await asyncio.sleep(KEEPER_S)

    async def _tenants(self) -> list[str | None]:
        """The shared scope with isolation off; with it on, the tenants whose schema this process has
        already opened, as the due-item scheduler does: reading never creates one."""
        pool = self._app.state.store.pool
        if not pool.enforced:
            return [None]
        return [t for t in await pool.provisioner.known_tenants() if t in pool.provisioner._ready]

    # ── one tenant's work ────────────────────────────────────────────────────

    def _clock(self) -> datetime:
        clock = getattr(self._app.state, "clock", None)
        return clock() if clock else datetime.now(UTC)

    def _store(self) -> AgentStore:
        return AgentStore.for_app(self._app)

    def _saved(self) -> SavedStates:
        return SavedStates(self._app.state.store.pool, self._clock)

    async def _work(self, worker: _Worker, tenant: str | None) -> None:
        with _scope(tenant):
            last, times = None, 0
            while worker.again:
                worker.again = False
                try:
                    while (run := await self._next()) is not None:
                        last, times = run.id, times + 1 if run.id == last else 1
                        if times > MAX_RETURNS:                 # it is picked up and goes nowhere
                            await self._fail(run, "no_progress", tenant)
                        else:
                            await self._drive(worker, run, tenant)
                except Exception as exc:  # noqa: BLE001 - the rows stand; the keeper wakes it again
                    log.error("runs: the worker stopped error=%s", type(exc).__name__)

    async def _next(self) -> r.Run | None:
        store, open_runs = self._store(), await self._store().open_runs()
        for run in open_runs:
            if run.state == r.RUNNING:
                return run
        for run in open_runs:
            if run.state in (r.WAITING_APPROVAL, r.PAUSED) and await self._may_resume(run):
                with contextlib.suppress(r.NotAllowed):         # cancelled at this moment
                    return await store.move_run(run.id, r.RUNNING)
        return await store.claim_next()

    async def _may_resume(self, run: r.Run) -> bool:
        try:
            state = await self._saved().load(run.id)
        except s.StateUnreadable:
            return True                                         # _drive ends it
        if run.state == r.WAITING_APPROVAL:
            proposal = await self._store().proposal(state.proposal) if state and state.proposal else None
            return proposal is None or proposal.state != r.WAITING
        return (await self._store().agent_states()).get(self._needs(state), r.AGENT_RUNNING) == r.AGENT_RUNNING

    def _needs(self, state: s.RunState | None) -> str:
        """The role that takes the next step."""
        if state is None:
            return COORDINATOR
        return state.next if state.next in agent_roles(self._app) else state.agent

    async def _drive(self, worker: _Worker, run: r.Run, tenant: str | None) -> None:
        """Take a running run as far as it goes: to its end, to a wait, or to an interruption."""
        store, saved = self._store(), self._saved()
        try:
            state = await saved.load(run.id)
        except s.StateUnreadable:
            log.error("runs: run=%s saved state is not readable and is not used", run.id)
            await self._fail(run, "state_unreadable", tenant)
            return
        if state is None:
            if run.handoffs or run.model_calls or run.tool_calls:
                await self._fail(run, "state_missing", tenant)
                return
            state = s.RunState(next=COORDINATOR, agent=COORDINATOR, task=run.request)
        state.since = state.since or self._clock().isoformat()
        await saved.save(run.id, state)
        team = Team(self._app, run, store=store, saved=saved, limits=self.limits, model=self._model,
                    clock=self._clock, quiet=self._quiet)
        try:
            if state.next != s.END:
                worker.team, worker.run_id = team, run.id
                with traces.running(self._app, run.id, session=run.session_id, turn=run.turn_id):         # the task takes the run's trace with it
                    worker.steps = asyncio.create_task(self._graph.walk(state, team.step, max_steps=self._max_steps))
                try:
                    await worker.steps
                finally:
                    steps, worker.steps, worker.team, worker.run_id = worker.steps, None, None, None
                    await _end([steps])
            if state.next == s.END:
                self._deliver(await team.close(state), tenant)
            elif state.next == s.APPROVAL:
                self._say(delivery.announce, run, tenant, "run-announcement")
        except Interrupted:
            await self._stopped_early(run, tenant)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():             # the engine stops, or an erase
                raise
            await self._stopped_early(run, tenant)
        except self._graph.StepsExhausted:
            await self._fail(run, "steps", tenant)
        except Exception as exc:  # noqa: BLE001 - one run's fault ends that run
            log.error("runs: run=%s failed error=%s", run.id, type(exc).__name__)
            await self._fail(run, "engine_error", tenant)

    async def _stopped_early(self, run: r.Run, tenant: str | None) -> None:
        """The saved state is the last whole step. A paused role parks the run there; a stopped one
        ends it. Otherwise the run ended, or it goes on at once."""
        store, saved = self._store(), self._saved()
        now = await store.run(run.id)
        if now is None or now.state != r.RUNNING:
            if now is not None and now.state in r.ENDED_STATES:
                trace_run(self._app, now)
            return
        state = await saved.load(run.id)
        role = (await store.agent_states()).get(self._needs(state), r.AGENT_RUNNING)
        with contextlib.suppress(r.NotAllowed):
            if role == r.AGENT_STOPPED:
                stopped = await store.move_run(run.id, r.CANCELLED, error_code="agent_stopped")
                if stopped is not None:
                    trace_run(self._app, stopped)
            elif role == r.AGENT_PAUSED:
                if state is not None and state.since:
                    away = (self._clock() - datetime.fromisoformat(state.since)).total_seconds()
                    state.used_s, state.since = state.used_s + max(0.0, away), None
                    await saved.save(run.id, state)
                await store.move_run(run.id, r.PAUSED)

    async def _fail(self, run: r.Run, code: str, tenant: str | None) -> None:
        with contextlib.suppress(r.NotAllowed):
            failed = await self._store().move_run(run.id, r.FAILED, error_code=code)
            if failed is not None:
                trace_run(self._app, failed)
            self._deliver(failed, tenant)

    async def _interrupt(self, worker: _Worker, tenant: str | None) -> None:
        """A change came in while a run is at work. When it stops this run or its role, do not wait for
        the model. Anything else under way (a tool call) is finished; the next step then stops."""
        run_id = worker.run_id
        if run_id is None:
            return
        with _scope(tenant):
            run = await self._store().run(run_id)
            states = await self._store().agent_states()
        stopped = (run is None or run.state != r.RUNNING
                   or states.get(run.current_agent, r.AGENT_RUNNING) != r.AGENT_RUNNING)
        if stopped and worker.run_id == run_id and worker.team.may_interrupt and worker.steps is not None:
            worker.steps.cancel()

    async def _quiet(self, seconds: float) -> None:
        until = time.monotonic() + seconds
        while reply_in_progress(self._app) and time.monotonic() < until:
            await asyncio.sleep(QUIET_POLL_S)

    def _deliver(self, run: r.Run | None, tenant: str | None) -> None:
        """The client has been sent the event (the store does). The engine's own device may say it."""
        if run is not None:
            self._say(delivery.speak, run, tenant, "run-delivery")

    def _say(self, how, run: r.Run, tenant: str | None, name: str) -> None:
        if getattr(self._app.state, "voice_host", None) is None:
            return

        async def say() -> None:
            with _scope(tenant):
                await how(self._app, run, tenant)

        self._spawn(say(), tenant, name)


async def _end(tasks) -> None:
    tasks = [t for t in tasks if t is not None]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


class Unavailable:
    """An engine that takes requests and cannot run them, with the reason the roster shows."""

    def __init__(self, reason: str) -> None:
        self.unavailable_reason = reason

    def notify(self, run_id: str | None) -> None:
        return None


def make_runner(app, limits: Limits) -> RunLane | Unavailable:
    try:
        return RunLane(app, limits)
    except ImportError as exc:
        log.warning("runs: not available, a library is missing error=%s", type(exc).__name__)
        return Unavailable(NOT_INSTALLED)
