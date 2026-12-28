"""Runs, the journal and approvals against Postgres (migrations 029 to 031). The test database only,
in throwaway schemas; no model and no tool runs."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

import psycopg
import pytest

from app.local.agents import records as r
from app.local.agents.store import AgentStore
from app.local.tools.spec import ArgsError
from tests.agents.helpers import ARGS, MARKER, REMINDER, in_force, running_run, waiting_proposal

SETTING = "voxscribe.erase_tenant_data"


async def _refused(code: str, call) -> None:
    with pytest.raises(r.NotAllowed) as err:
        await call
    assert err.value.code == code


# ── runs ─────────────────────────────────────────────────────────────────────────────────


async def test_runs_are_off_until_the_owner_turns_them_on_and_three_may_wait(store):
    assert not await store.enabled()
    await _refused("runs_disabled", store.create_run("x", origin_kind="typed"))
    await store.set_enabled(True)
    results = await asyncio.gather(*(store.create_run(str(n), origin_kind="typed") for n in range(6)),
                                   return_exceptions=True)
    assert sum(isinstance(x, r.Run) for x in results) == 3
    assert {x.code for x in results if isinstance(x, r.NotAllowed)} == {"queue_full"}


async def test_one_run_at_a_time_whoever_asks(store, clock):
    await store.set_enabled(True)
    first = await store.create_run("one", origin_kind="typed")
    clock.forward(seconds=1)
    second = await store.create_run("two", origin_kind="typed")
    claims = await asyncio.gather(*(store.claim_next() for _ in range(4)))
    assert [c.id for c in claims if c] == [first.id]
    await _refused("run_busy", store.move_run(second.id, r.RUNNING))
    await store.move_run(first.id, r.FINISHED, result="done")
    assert (await store.claim_next()).id == second.id


async def test_nothing_starts_with_runs_off_or_the_coordinator_paused(store):
    await store.set_enabled(True)
    await store.create_run("one", origin_kind="typed")
    await store.set_enabled(False)
    assert await store.claim_next() is None
    await store.set_enabled(True)
    await store.set_agent_state("coordinator", r.AGENT_PAUSED)
    assert await store.claim_next() is None
    await store.set_agent_state("coordinator", r.AGENT_RUNNING)
    assert await store.claim_next() is not None


async def test_a_run_keeps_its_times_counters_and_marks(store, clock, published):
    run = await running_run(store)
    await store.record_step(run.id, r.Step(kind=r.HANDOFF, agent="coordinator"))
    await store.record_step(run.id, r.Step(kind=r.MODEL_CALL, agent="researcher", tokens_in=10, tokens_out=5),
                            tainted=True)
    await store.record_step(run.id, r.Step(kind=r.TOOL_CALL, agent="researcher", ref_id="t1"), private_read=True)
    await store.move_run(run.id, r.RUNNING)
    clock.forward(minutes=1)
    done = await store.move_run(run.id, r.FINISHED, agent="coordinator", result=f"the {MARKER} is there")
    assert (done.model_calls, done.tool_calls, done.handoffs, done.tokens) == (1, 1, 1, 15)
    assert done.tainted and done.private_read and done.finished_at - done.started_at == timedelta(minutes=1)
    await _refused("run_state", store.move_run(run.id, r.RUNNING))
    assert (await store.move_run(run.id, r.DELIVERED)).delivered_at is not None
    assert [d["state"] for k, d in published if k == "run.state"] == [
        "queued", "running", "waiting_approval", "running", "finished", "delivered"]
    assert ("run.result", {"runId": run.id}) in published


async def test_cancelling_a_run_closes_what_it_had_waiting(store, published):
    run = await running_run(store)
    waiting, agreed = await waiting_proposal(store, run.id), await waiting_proposal(store, run.id)
    await store.approve(agreed.id, args_digest=agreed.args_digest, tool_version=in_force)
    await store.move_run(run.id, r.CANCELLED)
    states = {p.id: p.state for p in await store.proposals()}
    assert states == {waiting.id: r.DECLINED, agreed.id: r.VOID}
    assert await store.take_approval(run.id, "researcher", REMINDER.name, REMINDER.version,
                                     agreed.args_digest) is None


async def test_pages_of_runs_hold_each_run_once(store):
    await store.set_enabled(True)
    made = []
    for n in range(5):                              # the same instant: the id breaks the tie
        run = await store.create_run(str(n), origin_kind="typed")
        await store.move_run(run.id, r.CANCELLED)
        made.append(run.id)
    seen, before = [], None
    while page := await store.runs(limit=2, before=before):
        seen += [run.id for run in page]
        before = (page[-1].created_at, page[-1].id)
    assert sorted(seen) == sorted(made)


# ── the journal ──────────────────────────────────────────────────────────────────────────


async def test_the_stored_chain_is_whole_and_an_altered_row_is_found(store, db):
    run = await running_run(store)
    await asyncio.gather(*(store.record_step(run.id, r.Step(kind=r.MODEL_CALL, agent="writer", tokens_in=n))
                           for n in range(8)))
    journal = await store.journal(run.id)
    assert [e.seq for e in journal] == list(range(1, 12)) and r.first_bad_seq(journal) is None
    assert journal[0].step.kind == r.START

    for statement in ("UPDATE run_journal SET outcome = 'ok'", "DELETE FROM run_journal",
                      "TRUNCATE run_journal", "TRUNCATE agent_runs CASCADE"):
        async with db.pool.connection() as conn:
            with pytest.raises(psycopg.errors.RestrictViolation):
                await conn.execute(statement)
            await conn.rollback()

    async with db.pool.connection() as conn:        # an administrator with the triggers off
        await conn.execute("ALTER TABLE run_journal DISABLE TRIGGER USER")
        await conn.execute("UPDATE run_journal SET outcome = 'Not A Code' WHERE seq = 5")
        await conn.commit()
    assert r.first_bad_seq(await store.journal(run.id)) == 5


async def test_the_erase_door_opens_for_delete_and_never_for_update(store, db):
    await running_run(store)
    async with db.pool.connection() as conn, conn.transaction():
        await conn.execute(f"SET LOCAL {SETTING} = 'on'")
        with pytest.raises(psycopg.errors.RestrictViolation):
            async with conn.transaction():
                await conn.execute("UPDATE run_journal SET outcome = 'ok'")
        await conn.execute("DELETE FROM run_journal")


# ── approvals ────────────────────────────────────────────────────────────────────────────


async def test_a_yes_is_bound_to_its_arguments_and_used_once(store):
    run = await running_run(store)
    p = await waiting_proposal(store, run.id)
    assert p.state == r.WAITING and p.read_back == f"tomorrow at nine, {MARKER}. Shall I set it?"
    await _refused("approval_mismatch", store.approve(p.id, args_digest="0" * 64, tool_version=in_force))
    assert await store.take_approval(run.id, p.agent, p.tool, p.tool_version, p.args_digest) is None
    assert (await store.approve(p.id, args_digest=p.args_digest, tool_version=in_force)).state == r.APPROVED
    await _refused("approval_used", store.approve(p.id, args_digest=p.args_digest, tool_version=in_force))
    await _refused("approval_used", store.decline(p.id))

    call = dict(run_id=run.id, agent=p.agent, tool=p.tool, tool_version=p.tool_version, digest=p.args_digest)
    for name, other in (("agent", "bookhound"), ("tool", "reminder.cancel"), ("tool_version", "v0"),
                        ("digest", "0" * 64)):
        assert await store.take_approval(**{**call, name: other}) is None
    taken = await asyncio.gather(*(store.take_approval(**call) for _ in range(4)))
    assert [t.id for t in taken if t] == [p.id]
    await store.finish_execution(p.id, "call-1", executed=True)
    (after,) = await store.proposals()
    assert after.state == r.EXECUTED and after.tool_call_id == "call-1"


async def test_of_two_at_once_one_wins(store, published):
    run = await running_run(store)
    p = await waiting_proposal(store, run.id)
    results = await asyncio.gather(
        *(store.approve(p.id, args_digest=p.args_digest, tool_version=in_force) for _ in range(2)),
        store.decline(p.id), return_exceptions=True)
    won = [x for x in results if isinstance(x, r.Proposal)]
    assert len(won) == 1 and all(x.code == "approval_used" for x in results if x not in won)
    assert sum(k == "approval.decided" for k, _ in published) == 1
    assert sum(e.step.kind == r.DECISION for e in await store.journal(run.id)) == 1


async def test_a_proposal_expires(store, clock):
    run = await running_run(store)
    first, second = await waiting_proposal(store, run.id), await waiting_proposal(store, run.id)
    clock.forward(hours=24)
    await _refused("approval_expired", store.approve(first.id, args_digest=first.args_digest,
                                                     tool_version=in_force))
    assert await store.expire_proposals() == [run.id]           # the second; the first closed above
    assert {p.state for p in await store.proposals()} == {r.EXPIRED}
    await _refused("approval_expired", store.approve(second.id, args_digest=second.args_digest,
                                                     tool_version=in_force))


@pytest.mark.parametrize("version", ["another", None])
async def test_a_changed_or_missing_tool_voids_the_proposal(store, version):
    run = await running_run(store)
    p = await waiting_proposal(store, run.id)
    for _ in range(2):
        await _refused("approval_void", store.approve(p.id, args_digest=p.args_digest,
                                                      tool_version=lambda _p: version))
    assert (await store.proposals())[0].state == r.VOID


async def test_withdrawing_a_tool_voids_its_unused_approvals(store):
    run = await running_run(store)
    waiting, agreed = await waiting_proposal(store, run.id), await waiting_proposal(store, run.id)
    await store.approve(agreed.id, args_digest=agreed.args_digest, tool_version=in_force)
    await store.set_tool_blocked("researcher", REMINDER.name, True)
    assert {p.id: p.state for p in await store.proposals()} == {waiting.id: r.VOID, agreed.id: r.VOID}
    late = await waiting_proposal(store, run.id)
    await _refused("approval_void", store.approve(late.id, args_digest=late.args_digest, tool_version=in_force))
    await store.set_tool_blocked("researcher", REMINDER.name, False)
    assert await store.tool_blocks() == set()


async def test_five_wait_a_blocked_one_is_never_offered_and_bad_arguments_store_nothing(store, published):
    run = await running_run(store)
    blocked = await waiting_proposal(store, run.id, verdict=r.BLOCKED)
    assert blocked.state == r.VOID and not [k for k, _ in published if k == "approval.waiting"]
    with pytest.raises(ArgsError):
        await store.propose(run.id, "researcher", REMINDER, {**ARGS, "extra": 1}, reviewer_verdict=r.PASSED)
    results = await asyncio.gather(*(waiting_proposal(store, run.id) for _ in range(7)), return_exceptions=True)
    assert sum(isinstance(x, r.Proposal) for x in results) == 5
    assert {x.code for x in results if isinstance(x, r.NotAllowed)} == {"too_many_waiting"}


async def test_waiting_proposals_survive_a_new_store(store, db, clock):
    run = await running_run(store)
    p = await waiting_proposal(store, run.id)
    again = AgentStore(db.pool, clock=clock, publish=lambda *_: None)
    assert [x.id for x in await again.proposals(state=r.WAITING)] == [p.id]


async def test_stop_and_withdraw_and_approve_at_once_do_not_wait_for_each_other(store):
    run = await running_run(store)
    p = await waiting_proposal(store, run.id)
    async with asyncio.timeout(10):
        results = await asyncio.gather(
            store.approve(p.id, args_digest=p.args_digest, tool_version=in_force),
            store.set_tool_blocked("researcher", REMINDER.name, True),
            store.set_agent_state("researcher", r.AGENT_STOPPED, ends=lambda _: True),
            store.expire_proposals(), waiting_proposal(store, run.id), return_exceptions=True)
    assert not [x for x in results if isinstance(x, psycopg.Error)]
    assert r.first_bad_seq(await store.journal(run.id)) is None


# ── no content anywhere but the rows that own it ─────────────────────────────────────────


async def test_no_word_of_a_run_is_in_a_log_an_event_or_the_journal(store, db, published, caplog):
    with caplog.at_level(logging.DEBUG):
        run = await running_run(store)
        p = await waiting_proposal(store, run.id)
        await store.approve(p.id, args_digest=p.args_digest, tool_version=in_force)
        await store.move_run(run.id, r.RUNNING)
        await store.move_run(run.id, r.FINISHED, result=f"the {MARKER}")
    async with db.pool.connection() as conn:
        rows = await (await conn.execute("SELECT row_to_json(j)::text FROM run_journal j")).fetchall()
    assert rows and MARKER not in str(rows)
    assert published and MARKER not in json.dumps(published)
    assert "app.local.agents" in caplog.text and MARKER not in caplog.text
