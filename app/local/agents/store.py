"""The one place that reads and writes the agent tables (migrations 029 to 031).

Every method is one transaction, and a change and the journal record that states it are in the same
one: a step whose record cannot be written does not happen (VOX-AGT-008 item 5). Rows are the
tenant's in scope, which the pool selects (app/local/tenancy.py). No time is read here from the
system clock: the store is given one.

Locks are always taken in this order, so no two methods wait for each other: the settings row, then
run rows by id, then proposals.

Events go out after the commit and carry identifiers and states only. Logs carry identifiers,
states, counts and codes; never a request, a result, an argument or a read-back.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from app.local import events, tenancy
from app.local.agents import records as r
from app.local.agents import saved
from app.local.agents.roles import COORDINATOR
from app.local.agents.state import RunState
from app.local.tools.spec import ToolSpec, args_digest

log = logging.getLogger("app.local.agents.store")

_RUN_COLUMNS = tuple(f.name for f in fields(r.Run))
_PROPOSAL_COLUMNS = tuple(f.name for f in fields(r.Proposal))
_RUN = ", ".join(_RUN_COLUMNS)
_PROPOSAL = ", ".join(_PROPOSAL_COLUMNS)

_JOURNAL_COLUMNS = ("run_id", "seq", "tenant", *r.STEP_FIELDS, "prev_digest", "digest", "at")
_INSERT_JOURNAL = (f"INSERT INTO run_journal ({', '.join(_JOURNAL_COLUMNS)})"
                   f" VALUES ({', '.join(['%s'] * len(_JOURNAL_COLUMNS))})")

_FAILED = list(r.FAILURE_OUTCOMES)


def _now() -> datetime:
    return datetime.now(UTC)


async def _rows(conn, sql: str, params: tuple = ()) -> list[tuple]:
    return await (await conn.execute(sql, params)).fetchall()


def _run(row) -> r.Run:
    return r.Run(str(row[0]), *row[1:])


def _proposal(row) -> r.Proposal:
    return r.Proposal(str(row[0]), str(row[1]), *row[2:])


def _uuid(value: str) -> str | None:
    """An identifier from an address, or None when it cannot name a row."""
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


class AgentStore:
    def __init__(self, pool, *, clock: Callable[[], datetime] = _now,
                 publish: Callable[[str, dict], None] = events.publish) -> None:
        self._pool = pool
        self._clock = clock
        self._publish = publish

    @classmethod
    def for_app(cls, app) -> AgentStore:
        return cls(app.state.store.pool, clock=getattr(app.state, "clock", None) or _now)

    # ── settings, agent states, withdrawn tools ──────────────────────────────

    async def enabled(self) -> bool:
        async with self._pool.connection() as conn:
            row = await (await conn.execute("SELECT enabled FROM agent_settings")).fetchone()
        return bool(row and row[0])

    async def set_enabled(self, enabled: bool) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "INSERT INTO agent_settings (id, tenant, enabled, changed_at) VALUES (1, %s, %s, %s)"
                " ON CONFLICT (id) DO UPDATE SET enabled = EXCLUDED.enabled,"
                " changed_at = EXCLUDED.changed_at",
                (tenancy.current_tenant(), enabled, self._clock()))
            await conn.commit()
        log.info("agents: runs enabled=%s", enabled)

    async def agent_states(self) -> dict[str, str]:
        """The states that were set; a role that is not here is running."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute("SELECT agent, state FROM agent_states")).fetchall()
        return dict(rows)

    async def set_agent_state(self, agent: str, state: str, *,
                              ends: Callable[[r.Run], bool] | None = None) -> list[str]:
        """Record the owner's pause, resume or stop. With `ends`, every open run it picks is
        cancelled in the same transaction; returns the ids of those runs."""
        if state not in r.AGENT_STATES:
            raise ValueError("unknown agent state")
        ended: list[r.Run] = []
        closed: list[r.Proposal] = []
        async with self._pool.connection() as conn, conn.transaction():
            now = self._clock()
            if ends is not None:
                for run in await self._lock_open_runs(conn):
                    if ends(run):
                        done, shut = await self._move(conn, run, r.CANCELLED, now, error_code="agent_stopped")
                        ended.append(done)
                        closed += shut
            changed = await (await conn.execute(
                "INSERT INTO agent_states (agent, tenant, state, changed_at, changed_by)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (agent) DO UPDATE SET"
                " state = EXCLUDED.state, changed_at = EXCLUDED.changed_at, changed_by = EXCLUDED.changed_by"
                " WHERE agent_states.state <> EXCLUDED.state RETURNING agent",
                (agent, tenancy.current_tenant(), state, now, r.BY_APP))).fetchone()
        for run in ended:
            self._run_changed(run)
        self._proposals_changed(closed)
        if changed:
            self._publish("agent.state", {"agent": agent, "state": state})
            log.info("agents: agent=%s state=%s runs_ended=%d", agent, state, len(ended))
        return [run.id for run in ended]

    async def tool_blocks(self) -> set[tuple[str, str]]:
        async with self._pool.connection() as conn:
            rows = await (await conn.execute("SELECT agent, tool FROM agent_tool_blocks")).fetchall()
        return {(agent, tool) for agent, tool in rows}

    async def set_tool_blocked(self, agent: str, tool: str, blocked: bool) -> None:
        """Withdraw a tool from a role, or give it back. A proposal of that role for that tool that
        has not run is void (VOX-AGT-006 item 7)."""
        closed: list[r.Proposal] = []
        async with self._pool.connection() as conn, conn.transaction():
            now = self._clock()
            if blocked:
                await conn.execute(
                    "INSERT INTO agent_tool_blocks (agent, tool, tenant, blocked_at) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING", (agent, tool, tenancy.current_tenant(), now))
                closed = await self._close(
                    conn, "agent = %s AND tool = %s AND used_at IS NULL", (agent, tool),
                    from_states=(r.WAITING, r.APPROVED), to=r.VOID, now=now)
            else:
                await conn.execute("DELETE FROM agent_tool_blocks WHERE agent = %s AND tool = %s",
                                   (agent, tool))
        self._proposals_changed(closed)
        log.info("agents: agent=%s tool=%s blocked=%s voided=%d", agent, tool, blocked, len(closed))

    # ── runs ─────────────────────────────────────────────────────────────────

    async def create_run(self, request: str, *, origin_kind: str, session_id: str | None = None,
                         turn_id: str | None = None, state: RunState | None = None) -> r.Run:
        """Queue a run and write its start record. Raises NotAllowed: runs_disabled, queue_full.
        `state` is where it begins, when more is known than its words: it is there before anybody can take the run."""
        if origin_kind not in r.ORIGINS:
            raise ValueError("unknown origin")
        run_id, now = str(uuid.uuid4()), self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            if not await self._lock_settings(conn):
                raise r.NotAllowed("runs_disabled")
            queued = await (await conn.execute(
                "SELECT count(*) FROM agent_runs WHERE state = %s", (r.QUEUED,))).fetchone()
            if queued[0] >= r.MAX_QUEUED:
                raise r.NotAllowed("queue_full")
            run = _run(await (await conn.execute(
                "INSERT INTO agent_runs (id, tenant, state, origin_kind, session_id, turn_id, request,"
                f" created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_RUN}",
                (run_id, tenancy.current_tenant(), r.QUEUED, origin_kind, session_id, turn_id, request,
                 now))).fetchone())
            digest, chars = r.text_ref(run_id, request)
            await self._append(conn, run_id, r.Step(kind=r.START, ref_kind=origin_kind, outcome=r.QUEUED,
                                                    input_digest=digest, input_chars=chars), now)
            if state is not None:
                await saved.write(conn, run_id, state, now)
        self._run_changed(run)
        return run

    async def run(self, run_id: str) -> r.Run | None:
        if (key := _uuid(run_id)) is None:
            return None
        async with self._pool.connection() as conn:
            row = await (await conn.execute(f"SELECT {_RUN} FROM agent_runs WHERE id = %s", (key,))).fetchone()
        return _run(row) if row else None

    async def runs(self, *, state: str | None = None, limit: int = 50,
                   before: tuple[datetime, str] | None = None) -> list[r.Run]:
        """Newest first. `before` is (created_at, id) of the last run already seen."""
        where, params = ["TRUE"], []
        if state is not None:
            where.append("state = %s")
            params.append(state)
        if before is not None:
            where.append("(created_at, id) < (%s, %s)")
            params += [before[0], before[1]]
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                f"SELECT {_RUN} FROM agent_runs WHERE {' AND '.join(where)}"
                " ORDER BY created_at DESC, id DESC LIMIT %s", (*params, limit))).fetchall()
        return [_run(row) for row in rows]

    async def claim_next(self) -> r.Run | None:
        """Start the oldest queued run. None when there is none, when one is running, when runs are
        turned off and when the coordinator, who every run starts with, is paused or stopped. Two
        callers never get the same run."""
        try:
            async with self._pool.connection() as conn, conn.transaction():
                if not await self._lock_settings(conn):
                    return None
                row = await (await conn.execute(
                    f"SELECT {_RUN} FROM agent_runs WHERE state = %s"
                    " AND NOT EXISTS (SELECT 1 FROM agent_runs WHERE state = %s)"
                    " AND NOT EXISTS (SELECT 1 FROM agent_states WHERE agent = %s AND state <> %s)"
                    " ORDER BY created_at, id LIMIT 1 FOR UPDATE",
                    (r.QUEUED, r.RUNNING, COORDINATOR, r.AGENT_RUNNING))).fetchone()
                if row is None:
                    return None
                run, _ = await self._move(conn, _run(row), r.RUNNING, self._clock())
        except psycopg.errors.UniqueViolation:      # another run went on at this moment
            return None
        self._run_changed(run)
        return run

    async def move_run(self, run_id: str, to: str, *, agent: str | None = None, result: str | None = None,
                       error_code: str | None = None, limit_hit: str | None = None) -> r.Run | None:
        """Change a run's state, with its journal record. None when there is no such run; raises
        NotAllowed (run_state, run_busy) when the change is not allowed. A run that ends closes the
        proposals it still had waiting. `agent` is the role that has the work now."""
        if (key := _uuid(run_id)) is None:
            return None
        try:
            async with self._pool.connection() as conn, conn.transaction():
                run = await self._lock_run(conn, key)
                if run is None:
                    return None
                run, closed = await self._move(conn, run, to, self._clock(), agent=agent, result=result,
                                               error_code=error_code, limit_hit=limit_hit)
        except psycopg.errors.UniqueViolation:      # agent_runs_one_running
            raise r.NotAllowed("run_busy") from None
        self._run_changed(run)
        self._proposals_changed(closed)
        return run

    async def record_step(self, run_id: str, step: r.Step, *, tainted: bool = False,
                          private_read: bool = False, working: bool = False) -> r.JournalRecord:
        """Append one record to a run's journal and keep the run's counters, its current agent and
        its two marks in step with it. The marks only ever go on. Raises NotAllowed (run_missing).

        `working` is what the runner says for a step it is about to take or has just taken: the
        record is refused (run_state, agent_paused) when the run was cancelled or the step's agent
        was paused or stopped meanwhile, and then the step does not count and does not happen."""
        async with self._pool.connection() as conn, conn.transaction():
            run = await self._lock_run(conn, run_id)
            if run is None:
                raise r.NotAllowed("run_missing")
            if working:
                if run.state != r.RUNNING:
                    raise r.NotAllowed("run_state")
                if await _rows(conn, "SELECT 1 FROM agent_states WHERE agent = %s AND state <> %s",
                               (step.agent, r.AGENT_RUNNING)):
                    raise r.NotAllowed("agent_paused")
            record = await self._append(conn, run_id, step, self._clock())
            await conn.execute(
                "UPDATE agent_runs SET model_calls = model_calls + %s, tool_calls = tool_calls + %s,"
                " handoffs = handoffs + %s, tokens = tokens + %s, tainted = tainted OR %s,"
                " private_read = private_read OR %s, current_agent = COALESCE(%s, current_agent)"
                " WHERE id = %s",
                (int(step.kind == r.MODEL_CALL), int(step.kind == r.TOOL_CALL), int(step.kind == r.HANDOFF),
                 (step.tokens_in or 0) + (step.tokens_out or 0), tainted, private_read, step.agent, run_id))
        return record

    async def open_runs(self) -> list[r.Run]:
        """Every run that has not ended, oldest first."""
        async with self._pool.connection() as conn:
            rows = await _rows(conn, f"SELECT {_RUN} FROM agent_runs WHERE state = ANY(%s)"
                                     " ORDER BY created_at, id", (list(r.OPEN_STATES),))
        return [_run(row) for row in rows]

    async def deliver(self, run_id: str, clauses: Iterable[tuple[str, str]],
                      policy_version: str) -> bool:
        """The result was given: one record per clause, (its gate record's id, its decision), and the
        mark, in one transaction. False when it had been given before, and nothing is written then:
        of two deliverers one wins. A finished run becomes delivered; one that failed or was
        cancelled keeps its state."""
        async with self._pool.connection() as conn, conn.transaction():
            run, now = await self._lock_run(conn, run_id), self._clock()
            if run is None or run.delivered_at is not None or run.state in r.OPEN_STATES:
                return False
            for ref_id, decision in clauses:
                await self._append(conn, run.id, r.Step(
                    kind=r.DELIVERY, ref_kind="gate_record", ref_id=ref_id, outcome=decision,
                    policy_version=policy_version), now)
            if run.state == r.FINISHED:
                run, _ = await self._move(conn, run, r.DELIVERED, now)
            else:
                await conn.execute("UPDATE agent_runs SET delivered_at = %s WHERE id = %s", (now, run.id))
        if run.state == r.DELIVERED:
            self._run_changed(run)
        return True

    async def tool_status(self, call_id: str) -> str | None:
        """The status on a tool call's audit row; None when the row was never written."""
        async with self._pool.connection() as conn:
            rows = await _rows(conn, "SELECT status FROM tool_calls WHERE id = %s", (call_id,))
        return rows[0][0] if rows else None

    async def journal(self, run_id: str) -> list[r.JournalRecord]:
        """A run's records in order. Check them with records.first_bad_seq()."""
        if (key := _uuid(run_id)) is None:
            return []
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                f"SELECT seq, at, prev_digest, digest, {', '.join(r.STEP_FIELDS)} FROM run_journal"
                " WHERE run_id = %s ORDER BY seq", (key,))).fetchall()
        return [_journal_record(key, row) for row in rows]

    async def write_receipts(self, run_id: str) -> list[str]:
        """The tools with an executed write of this run: what lets a sentence of its result claim
        an action (VOX-SAF-005)."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                "SELECT DISTINCT tool FROM tool_calls WHERE task_id = %s AND status = 'executed'"
                " AND side_effect IN ('write', 'irreversible')", (run_id,))).fetchall()
        return [row[0] for row in rows]

    async def used_tool(self, run_id: str, prefix: str) -> bool:
        """Whether this run called a tool whose name starts so."""
        async with self._pool.connection() as conn:
            return bool(await _rows(conn, "SELECT 1 FROM tool_calls WHERE task_id = %s AND starts_with(tool, %s)"
                                          " LIMIT 1", (run_id, prefix)))

    # ── proposals ────────────────────────────────────────────────────────────

    async def propose(self, run_id: str, agent: str, spec: ToolSpec, args: Mapping[str, Any], *,
                      reviewer_verdict: str, reviewer_note: str | None = None, read_back: str | None = None,
                      ttl: timedelta = timedelta(hours=r.PROPOSAL_TTL_HOURS)) -> r.Proposal:
        """Store a proposal the reviewer has judged. Raises ArgsError for arguments the tool's record
        refuses and NotAllowed (run_missing, run_state, too_many_waiting); nothing is stored then.
        One the reviewer blocked is stored void and never offered. The read-back is the record's own,
        filled from the checked arguments; a tool that has none (a read held back because its text
        would leave the device) needs `read_back`."""
        checked = spec.validate_args(args)
        proposal_id, now = str(uuid.uuid4()), self._clock()
        state = r.WAITING if reviewer_verdict == r.PASSED else r.VOID
        read_back = read_back or spec.render("readback", checked)
        async with self._pool.connection() as conn, conn.transaction():
            await self._lock_settings(conn)
            run = await self._lock_run(conn, run_id)
            if run is None:
                raise r.NotAllowed("run_missing")
            if run.state not in r.OPEN_STATES:
                raise r.NotAllowed("run_state")
            waiting = await (await conn.execute(
                "SELECT count(*) FROM proposals WHERE state = %s AND expires_at > %s",
                (r.WAITING, now))).fetchone()
            if state == r.WAITING and waiting[0] >= r.MAX_WAITING_PROPOSALS:
                raise r.NotAllowed("too_many_waiting")
            proposal = _proposal(await (await conn.execute(
                "INSERT INTO proposals (id, tenant, run_id, agent, tool, tool_version, side_effect, confirm,"
                " args, args_digest, read_back, state, reviewer_verdict, reviewer_note, tainted, created_at,"
                " expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                f" RETURNING {_PROPOSAL}",
                (proposal_id, tenancy.current_tenant(), run_id, agent, spec.name, spec.version,
                 spec.side_effect, spec.confirm, json.dumps(checked), args_digest(checked),
                 read_back, state, reviewer_verdict, reviewer_note, run.tainted, now,
                 now + ttl))).fetchone())
            await self._append(conn, run_id, r.Step(
                kind=r.PROPOSAL, agent=agent, ref_kind="proposal", ref_id=proposal_id,
                input_digest=proposal.args_digest, outcome=state), now)
        if state == r.WAITING:
            self._publish("approval.waiting", {"approvalId": proposal_id, "runId": run_id})
        log.info("agents: proposal=%s run=%s tool=%s state=%s", proposal_id, run_id, spec.name, state)
        return proposal

    async def proposal(self, proposal_id: str) -> r.Proposal | None:
        async with self._pool.connection() as conn:
            rows = await _rows(conn, f"SELECT {_PROPOSAL} FROM proposals WHERE id = %s", (_uuid(proposal_id),))
        return _proposal(rows[0]) if rows else None

    async def proposals(self, *, state: str | None = None, limit: int = 100) -> list[r.Proposal]:
        """Newest first."""
        where, params = ("state = %s", (state,)) if state is not None else ("TRUE", ())
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(
                f"SELECT {_PROPOSAL} FROM proposals WHERE {where} ORDER BY created_at DESC, id DESC LIMIT %s",
                (*params, limit))).fetchall()
        return [_proposal(row) for row in rows]

    async def expire_proposals(self) -> list[str]:
        """Close the waiting proposals whose time has passed. Returns their runs' ids."""
        now = self._clock()
        async with self._pool.connection() as conn, conn.transaction():
            closed = await self._close(conn, "expires_at <= %s", (now,), from_states=(r.WAITING,),
                                       to=r.EXPIRED, now=now)
        self._proposals_changed(closed)
        return [p.run_id for p in closed]

    async def approve(self, proposal_id: str, *, args_digest: str,
                      tool_version: Callable[[r.Proposal], str | None], decided_by: str = r.BY_APP,
                      turn: tuple[str, str | None] | None = None) -> r.Proposal | None:
        """A person's yes, bound to the arguments they were shown. None when there is no such
        proposal. Raises NotAllowed with one of the approval_ codes. Of two at once, one wins: the
        row is locked, and the second finds it decided. `tool_version` gives the version in force of
        the proposal's tool for its role, or None when the role may not use it any more. `turn` is the
        (session, turn) whose words decided, when a person said it."""
        refusal = None
        async with self._pool.connection() as conn, conn.transaction():
            proposal, now = await self._lock_proposal(conn, proposal_id), self._clock()
            if proposal is None:
                return None
            blocked = await (await conn.execute(
                "SELECT 1 FROM agent_tool_blocks WHERE agent = %s AND tool = %s",
                (proposal.agent, proposal.tool))).fetchone()
            refusal = r.decision_refusal(proposal, now, args_digest=args_digest,
                                         tool_version=None if blocked else tool_version(proposal))
            to = {None: r.APPROVED, r.EXPIRED_CODE: r.EXPIRED, r.VOID_CODE: r.VOID}.get(refusal)
            decided = None
            if to is not None and proposal.state == r.WAITING:
                decided = await self._decide(conn, proposal, to, now,
                                             decided_by if refusal is None else r.BY_ENGINE,
                                             turn if refusal is None else None)
        if decided is not None:
            self._proposals_changed([decided])
        if refusal is not None:
            raise r.NotAllowed(refusal)
        return decided

    async def decline(self, proposal_id: str, *, decided_by: str = r.BY_APP,
                      turn: tuple[str, str | None] | None = None) -> r.Proposal | None:
        """A person's no. A proposal already declined is returned as it is."""
        async with self._pool.connection() as conn, conn.transaction():
            proposal, now = await self._lock_proposal(conn, proposal_id), self._clock()
            if proposal is None or proposal.state == r.DECLINED:
                return proposal
            if proposal.state != r.WAITING:
                raise r.NotAllowed(r.decision_refusal(proposal, now, tool_version=None))
            proposal = await self._decide(conn, proposal, r.DECLINED, now, decided_by, turn)
        self._proposals_changed([proposal])
        return proposal

    async def take_approval(self, run_id: str, agent: str, tool: str, tool_version: str,
                            digest: str) -> r.Proposal | None:
        """Take the approval for one execution: an approved, unused proposal of this run whose tool,
        record version and argument digest equal the call's. None when there is none, and then the
        call must not run. Atomic, so one approval is taken once. Record how the call ended with
        finish_execution()."""
        async with self._pool.connection() as conn:
            row = await (await conn.execute(
                "UPDATE proposals SET used_at = %s WHERE id = (SELECT id FROM proposals WHERE run_id = %s"
                " AND agent = %s AND tool = %s AND tool_version = %s AND args_digest = %s AND state = %s"
                " AND used_at IS NULL ORDER BY decided_at LIMIT 1 FOR UPDATE SKIP LOCKED)"
                f" AND used_at IS NULL RETURNING {_PROPOSAL}",
                (self._clock(), run_id, agent, tool, tool_version, digest, r.APPROVED))).fetchone()
            await conn.commit()
        return _proposal(row) if row else None

    async def finish_execution(self, proposal_id: str, tool_call_id: str, *, executed: bool) -> None:
        """Tie the taken approval to its audit row; `executed` only when that row is a receipt. An
        approval whose call failed stays approved and used: it runs nothing again."""
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE proposals SET tool_call_id = %s, state = CASE WHEN %s THEN %s ELSE state END"
                " WHERE id = %s AND state = %s AND used_at IS NOT NULL",
                (tool_call_id, executed, r.EXECUTED, proposal_id, r.APPROVED))
            await conn.commit()

    # ── figures ──────────────────────────────────────────────────────────────

    async def activity(self) -> dict[str, r.Activity]:
        """Each agent's counts over everything stored, by name."""
        out: dict[str, r.Activity] = defaultdict(r.Activity)
        async with self._pool.connection() as conn:
            for agent, runs, tools, failures, last in await _rows(
                    conn,
                    "SELECT j.agent, count(DISTINCT j.run_id), count(t.id), count(*) FILTER (WHERE"
                    " t.status = ANY(%s) OR (j.kind = %s AND j.outcome = ANY(%s))), max(j.at)"
                    " FROM run_journal j LEFT JOIN tool_calls t ON j.kind = %s AND t.id = j.ref_id"
                    " WHERE j.agent IS NOT NULL GROUP BY j.agent",
                    (_FAILED, r.MODEL_CALL, _FAILED, r.TOOL_CALL)):
                out[agent] = r.Activity(None, last, runs, tools, failures)
            for run_id, agent in await _rows(
                    conn, "SELECT DISTINCT ON (current_agent) id, current_agent FROM agent_runs"
                          " WHERE state = ANY(%s) AND current_agent IS NOT NULL"
                          " ORDER BY current_agent, created_at DESC",
                    ([s for s in r.OPEN_STATES if s != r.QUEUED],)):
                out[agent].current_run_id = str(run_id)
        return out

    async def dashboard(self, period: timedelta) -> r.Dashboard:
        """The figures for the time since `period` ago: runs by when they were asked for, steps and
        tool calls by when they happened. What waits and what is active are as of now."""
        now = self._clock()
        since = now - period
        agents: dict[str, r.Figures] = defaultdict(r.Figures)
        totals = r.Figures()
        async with self._pool.connection() as conn:
            for agent, state, n in await _rows(
                    conn, "SELECT j.agent, a.state, count(DISTINCT a.id) FROM agent_runs a JOIN run_journal j"
                          " ON j.run_id = a.id WHERE a.created_at >= %s AND j.agent IS NOT NULL"
                          " GROUP BY j.agent, a.state", (since,)):
                agents[agent].runs_by_state[state] = n
            totals.runs_by_state = dict(await _rows(
                conn, "SELECT state, count(*) FROM agent_runs WHERE created_at >= %s GROUP BY state", (since,)))
            for agent, status, n in await _rows(
                    conn, "SELECT j.agent, t.status, count(*) FROM run_journal j JOIN tool_calls t"
                          " ON t.id = j.ref_id WHERE j.kind = %s AND j.at >= %s AND j.agent IS NOT NULL"
                          " AND t.status IS NOT NULL GROUP BY j.agent, t.status", (r.TOOL_CALL, since)):
                agents[agent].tool_calls_by_status[status] = n
            totals.tool_calls_by_status = dict(await _rows(     # called_at is text (migration 014)
                conn, "SELECT status, count(*) FROM tool_calls WHERE called_at::timestamptz >= %s"
                      " AND status IS NOT NULL GROUP BY status", (since,)))
            for is_total, agent, failed, p50, p95 in await _rows(
                    conn, "SELECT GROUPING(agent), agent, count(*) FILTER (WHERE outcome = ANY(%s)),"
                          " percentile_disc(0.5) WITHIN GROUP (ORDER BY duration_ms),"
                          " percentile_disc(0.95) WITHIN GROUP (ORDER BY duration_ms)"
                          " FROM run_journal WHERE kind = %s AND at >= %s GROUP BY GROUPING SETS ((agent), ())",
                    (_FAILED, r.MODEL_CALL, since)):
                if is_total or agent is not None:
                    target = totals if is_total else agents[agent]
                    target.failures, target.p50_ms, target.p95_ms = failed, p50, p95
            ((waiting,),) = await _rows(
                conn, "SELECT count(*) FROM proposals WHERE state = %s AND expires_at > %s", (r.WAITING, now))
            active = await _rows(conn, "SELECT id FROM agent_runs WHERE state = %s", (r.RUNNING,))
        for figures in (*agents.values(), totals):
            figures.failures += sum(figures.tool_calls_by_status.get(s, 0) for s in r.FAILURE_OUTCOMES)
        return r.Dashboard(agents, totals, waiting, str(active[0][0]) if active else None)

    # ── inside a transaction ─────────────────────────────────────────────────

    async def _lock_settings(self, conn) -> bool:
        """Lock the tenant's settings row, made if it is missing; returns whether runs are on."""
        await conn.execute("INSERT INTO agent_settings (id, tenant) VALUES (1, %s) ON CONFLICT DO NOTHING",
                           (tenancy.current_tenant(),))
        row = await (await conn.execute("SELECT enabled FROM agent_settings FOR UPDATE")).fetchone()
        return row[0]

    async def _lock_run(self, conn, run_id: str) -> r.Run | None:
        row = await (await conn.execute(
            f"SELECT {_RUN} FROM agent_runs WHERE id = %s FOR UPDATE", (run_id,))).fetchone()
        return _run(row) if row else None

    async def _lock_open_runs(self, conn) -> list[r.Run]:
        rows = await (await conn.execute(
            f"SELECT {_RUN} FROM agent_runs WHERE state = ANY(%s) ORDER BY id FOR UPDATE",
            (list(r.OPEN_STATES),))).fetchall()
        return [_run(row) for row in rows]

    async def _lock_proposal(self, conn, proposal_id: str) -> r.Proposal | None:
        """Lock a proposal and, before it, its run."""
        if (key := _uuid(proposal_id)) is None:
            return None
        row = await (await conn.execute("SELECT run_id FROM proposals WHERE id = %s", (key,))).fetchone()
        if row is None:
            return None
        await self._lock_run(conn, str(row[0]))
        return _proposal(await (await conn.execute(
            f"SELECT {_PROPOSAL} FROM proposals WHERE id = %s FOR UPDATE", (key,))).fetchone())

    async def _move(self, conn, run: r.Run, to: str, now: datetime, *, agent: str | None = None,
                    result: str | None = None, error_code: str | None = None,
                    limit_hit: str | None = None) -> tuple[r.Run, list[r.Proposal]]:
        """Move a locked run and journal it. Returns the run and the proposals that closed with it."""
        if not r.can_move(run.state, to):
            raise r.NotAllowed("run_state")
        ending = to in r.ENDED_STATES
        moved = _run(await (await conn.execute(
            "UPDATE agent_runs SET state = %s, current_agent = COALESCE(%s, current_agent),"
            " result = COALESCE(%s, result), error_code = COALESCE(%s, error_code),"
            " limit_hit = COALESCE(%s, limit_hit),"
            " started_at = CASE WHEN %s THEN COALESCE(started_at, %s) ELSE started_at END,"
            " finished_at = CASE WHEN %s THEN %s ELSE finished_at END,"
            " delivered_at = CASE WHEN %s THEN %s ELSE delivered_at END"
            f" WHERE id = %s RETURNING {_RUN}",
            (to, agent, result, error_code, limit_hit, to == r.RUNNING, now, ending, now,
             to == r.DELIVERED, now, run.id))).fetchone())
        closed = []
        if ending:      # nothing of a run that ended may be approved, or executed, later
            closed = await self._close(conn, "run_id = %s", (run.id,), from_states=(r.WAITING,),
                                       to=r.DECLINED, now=now)
            closed += await self._close(conn, "run_id = %s AND used_at IS NULL", (run.id,),
                                        from_states=(r.APPROVED,), to=r.VOID, now=now)
        digest, chars = r.text_ref(run.id, result) if result is not None else (None, None)
        await self._append(conn, run.id, r.Step(
            kind=r.END if ending else r.STATE, agent=moved.current_agent, outcome=to,
            output_digest=digest, output_chars=chars), now)
        return moved, closed

    async def _append(self, conn, run_id: str, step: r.Step, now: datetime) -> r.JournalRecord:
        """The next record of a run's chain. The caller holds the run's row lock."""
        last = await (await conn.execute(
            "SELECT seq, digest FROM run_journal WHERE run_id = %s ORDER BY seq DESC LIMIT 1",
            (run_id,))).fetchone()
        seq, prev = (last[0] + 1, last[1]) if last else (1, "")
        record = r.link(run_id, seq, step, now, prev)
        await conn.execute(_INSERT_JOURNAL, (
            run_id, seq, tenancy.current_tenant(), *(getattr(step, name) for name in r.STEP_FIELDS),
            record.prev_digest, record.digest, now))
        return record

    async def _close(self, conn, where: str, params: tuple, *, from_states: Iterable[str], to: str,
                     now: datetime) -> list[r.Proposal]:
        """Close every proposal that matches, with a decision record each. The engine decided."""
        states = list(from_states)
        run_ids = [str(row[0]) for row in await (await conn.execute(
            f"SELECT DISTINCT run_id FROM proposals WHERE state = ANY(%s) AND {where}",
            (states, *params))).fetchall()]
        if not run_ids:
            return []
        await conn.execute("SELECT 1 FROM agent_runs WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (run_ids,))
        rows = await (await conn.execute(
            f"SELECT {_PROPOSAL} FROM proposals WHERE state = ANY(%s) AND {where} ORDER BY id FOR UPDATE",
            (states, *params))).fetchall()
        return [await self._decide(conn, _proposal(row), to, now, r.BY_ENGINE) for row in rows]

    async def _decide(self, conn, proposal: r.Proposal, to: str, now: datetime, by: str,
                      turn: tuple[str, str | None] | None = None) -> r.Proposal:
        decided = _proposal(await (await conn.execute(
            "UPDATE proposals SET state = %s, decided_at = %s, decided_by = %s, decided_session = %s,"
            f" decided_turn = %s WHERE id = %s RETURNING {_PROPOSAL}",
            (to, now, by, *(turn or (None, None)), proposal.id))).fetchone())
        await self._append(conn, proposal.run_id, r.Step(
            kind=r.DECISION, agent=proposal.agent, ref_kind="proposal", ref_id=proposal.id,
            input_digest=proposal.args_digest, outcome=to), now)
        return decided

    # ── after the commit ─────────────────────────────────────────────────────

    def _run_changed(self, run: r.Run) -> None:
        self._publish("run.state", {"runId": run.id, "state": run.state, "agent": run.current_agent})
        if run.state in (r.FINISHED, r.FAILED):      # a failed run has its scripted line to give
            self._publish("run.result", {"runId": run.id})
        log.info("agents: run=%s state=%s agent=%s error=%s", run.id, run.state,
                 run.current_agent or "none", run.error_code or "none")

    def _proposals_changed(self, proposals: Iterable[r.Proposal]) -> None:
        for p in proposals:
            self._publish("approval.decided", {"approvalId": p.id, "state": p.state})
            log.info("agents: proposal=%s state=%s by=%s", p.id, p.state, p.decided_by)


def _journal_record(run_id: str, row) -> r.JournalRecord:
    seq, at, prev_digest, digest, *step = row
    return r.JournalRecord(run_id, seq, _stored_step(step), at, prev_digest, digest)


def _stored_step(values) -> r.Step:
    """A stored record's fields as they are. A row altered behind the engine's back may hold what
    Step refuses; it must still be read, so that the chain check can name it."""
    step = object.__new__(r.Step)
    for name, value in zip(r.STEP_FIELDS, values, strict=True):
        object.__setattr__(step, name, value)
    return step
