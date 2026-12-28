"""Check the journal of one run, or of every run of a tenant (VOX-AGT-008 item 4).

    uv run python -m app.local.agents.verify --run <id> [--tenant <schema>]
    uv run python -m app.local.agents.verify --all      [--tenant <schema>]

Reads only: no model, no network but the database's, and no migration (starting an engine would
migrate it). The database is the engine's own (VOXSCRIBE_DATABASE_URL). A run passes when

  - its chain of digests is whole
  - every tool call it names has its audit row, written for this run
  - every write that was executed has an approval of this run, used, for the same tool, record
    version and arguments
  - every delivered clause has its gate record

It prints one line per run and ends with 0 only when all of them pass. Identifiers and codes only.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass

import psycopg
from psycopg import sql

from app.local.agents import records as r
from app.local.agents.store import AgentStore


@dataclass(frozen=True)
class Problem:
    seq: int | None         # the first record that fails; None for a row no record names
    code: str               # chain, tool_row, approval or gate_record


class _One:
    """One connection that looks like the pool a store expects."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def connection(self):
        return self

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *_exc) -> None:
        return None


async def verify(pool, run_id: str) -> Problem | None:
    """The first thing wrong with a run's journal, or None."""
    journal = await AgentStore(pool).journal(run_id)
    if (bad := r.first_bad_seq(journal)) is not None:
        return Problem(bad, "chain")
    async with pool.connection() as conn:
        async def ids(statement: str, *params) -> set[str]:
            return {str(row[0]) for row in await (await conn.execute(statement, params)).fetchall()}

        rows = await ids("SELECT id FROM tool_calls WHERE task_id = %s", run_id)
        clauses = await ids("SELECT id FROM gate_records WHERE session_id = %s", f"run:{run_id}")
        unapproved = await ids(
            "SELECT t.id FROM tool_calls t WHERE t.task_id = %s AND t.status = 'executed'"
            " AND t.side_effect <> 'read' AND NOT EXISTS (SELECT 1 FROM proposals p"
            " WHERE p.run_id::text = t.task_id AND p.used_at IS NOT NULL AND p.tool = t.tool"
            " AND p.tool_version = t.tool_version AND p.args_digest = t.args_hash)", run_id)
        named = {e.step.ref_id for e in journal if e.step.kind == r.TOOL_CALL}
        unnamed = await ids("SELECT id FROM tool_calls WHERE task_id = %s AND status = 'executed'"
                            " AND NOT id = ANY(%s)", run_id, list(named))
    for entry in journal:
        step = entry.step
        if step.kind == r.TOOL_CALL and step.ref_id not in rows:
            return Problem(entry.seq, "tool_row")
        if step.kind == r.TOOL_CALL and step.ref_id in unapproved:
            return Problem(entry.seq, "approval")
        if step.kind == r.DELIVERY and step.ref_id not in clauses:
            return Problem(entry.seq, "gate_record")
    return Problem(None, "tool_row") if unnamed else None


async def main(argv: list[str] | None = None) -> int:
    from app.local.config import Config

    parser = argparse.ArgumentParser(prog="verify", description="Check the journal of background runs.")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--run", help="one run's id")
    which.add_argument("--all", action="store_true", help="every run of the tenant")
    parser.add_argument("--tenant", help="the tenant's schema; without it the shared one")
    args = parser.parse_args(argv)
    async with await psycopg.AsyncConnection.connect(Config.from_env().database_url, autocommit=True) as conn:
        await conn.execute("SET default_transaction_read_only = on")
        if args.tenant:
            await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(args.tenant)))
        rows = await (await conn.execute("SELECT id::text FROM agent_runs ORDER BY created_at")).fetchall()
        runs = [row[0] for row in rows if args.all or row[0] == args.run]
        if args.run and not runs:
            print(f"run={args.run} not found")
            return 2
        failed = 0
        for run_id in runs:
            problem = await verify(_One(conn), run_id)
            failed += problem is not None
            print(f"run={run_id} " + ("ok" if problem is None else f"failed at={problem.seq} check={problem.code}"))
    print(f"runs={len(runs)} failed={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
