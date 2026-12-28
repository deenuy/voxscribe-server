"""The control plane's routes: agents, runs, approvals, memory, dashboard and traces, in the real app
with fake providers. The test database only; nothing executes a run."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import tarfile
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from app.local import event_schema, events, tenancy
from app.local.agents import records as r
from app.local.agents.store import AgentStore
from app.local.connectors.catalog import CONNECTORS
from app.local.memory_store import records as m
from app.local.memory_store.store import MemoryStore
from tests.agents.helpers import MARKER, REMINDER, in_force, waiting_proposal
from tests.conftest import _DB_URL
from tests.test_tenancy import keys, tenant_engine  # noqa: F401 - fixtures
from tests.voice.unit.tool_fakes import load_profile

NEW_TABLES = ("agent_settings", "agent_states", "agent_tool_blocks", "agent_runs", "run_journal", "proposals",
              "memory_items", "memory_grants", "memory_events", "memory_uses", "trace_records", "eval_results")
AGENT_ROUTES = [
    ("GET", "/v1/agents"), ("PUT", "/v1/agents/enabled"), ("POST", "/v1/agents/writer/pause"),
    ("POST", "/v1/agents/writer/resume"), ("POST", "/v1/agents/writer/stop"),
    ("PUT", "/v1/agents/researcher/tools/web.search"), ("GET", "/v1/runs"), ("POST", "/v1/runs"),
    ("GET", "/v1/runs/x"), ("GET", "/v1/runs/x/journal"), ("GET", "/v1/runs/x/result"),
    ("POST", "/v1/runs/x/cancel"), ("GET", "/v1/approvals"), ("POST", "/v1/approvals/x/approve"),
    ("POST", "/v1/approvals/x/decline"),
]


@pytest.fixture
def app(client):
    return client._transport.app


async def _ok(call, status: int = 200) -> dict:
    res = await call
    assert res.status_code == status, res.text
    return res.json() if res.content else {}


async def _error(call, status: int, code: str) -> None:
    res = await call
    assert (res.status_code, res.json()["error"]) == (status, code), res.text


async def _run(client, app, request: str = f"look for the {MARKER}") -> str:
    """A run the researcher is working on."""
    await _ok(client.put("/v1/agents/enabled", json={"enabled": True}))
    run = await _ok(client.post("/v1/runs", json={"request": request}), 202)
    store = AgentStore.for_app(app)
    await store.claim_next()
    await store.record_step(run["id"], r.Step(kind=r.MODEL_CALL, agent="researcher", duration_ms=100, outcome="ok"))
    return run["id"]


# ── agents ───────────────────────────────────────────────────────────────────────────────


async def test_the_roster(client):
    roster = await _ok(client.get("/v1/agents"))
    assert (roster["enabled"], roster["available"]) == (False, False) and roster["unavailableReason"]
    assert [a["name"] for a in roster["agents"]] == ["coordinator", "researcher", "bookhound", "writer", "reviewer"]
    assert {a["state"] for a in roster["agents"]} == {"running"} and all(a["model"] for a in roster["agents"])
    researcher = roster["agents"][1]
    tools = {t["name"]: t for t in researcher["tools"]}
    assert tools["reminder.create"]["offered"] and not tools["web.search"]["offered"]    # privacy is offline
    assert researcher["counts"] == {"runs": 0, "toolCalls": 0, "failures": 0}


async def test_pause_resume_stop_and_withdraw(client, app):
    run_id = await _run(client, app)
    seen = await _ok(client.post("/v1/agents/researcher/pause"))
    assert seen["state"] == "paused" and seen["currentRunId"] == run_id and seen["counts"]["runs"] == 1
    assert (await _ok(client.post("/v1/agents/researcher/resume")))["state"] == "running"
    assert (await _ok(client.post("/v1/agents/writer/stop")))["unfinished"] == []
    stopped = await _ok(client.post("/v1/agents/researcher/stop"))
    assert (stopped["state"], stopped["unfinished"], stopped["currentRunId"]) == ("stopped", [run_id], None)
    run = await _ok(client.get(f"/v1/runs/{run_id}"))
    assert (run["state"], run["errorCode"]) == ("cancelled", "agent_stopped")

    after = await _ok(client.put("/v1/agents/researcher/tools/reminder.create", json={"blocked": True}))
    assert [t["name"] for t in after["tools"] if t["blocked"]] == ["reminder.create"]
    await _error(client.put("/v1/agents/writer/tools/reminder.create", json={"blocked": True}), 404, "not_found")
    await _error(client.post("/v1/agents/nobody/pause"), 404, "not_found")


async def test_stopping_the_coordinator_ends_every_open_run(client, app):
    run_id = await _run(client, app)
    queued = (await _ok(client.post("/v1/runs", json={"request": "second"}), 202))["id"]
    assert set((await _ok(client.post("/v1/agents/coordinator/stop")))["unfinished"]) == {run_id, queued}


async def test_the_runner_is_told_that_something_changed(client, app):
    class Runner:
        unavailable_reason, told = None, []

        def notify(self, run_id):
            self.told.append(run_id)

    app.state.agent_runner = Runner()
    assert (await _ok(client.get("/v1/agents")))["available"] is True
    run_id = await _run(client, app)
    await _ok(client.post(f"/v1/runs/{run_id}/cancel"))
    assert Runner.told == [None, run_id, run_id]


# ── runs ─────────────────────────────────────────────────────────────────────────────────


async def test_a_run_is_stored_queued_and_the_fourth_is_refused(client):
    await _error(client.post("/v1/runs", json={"request": "one"}), 409, "runs_disabled")
    await _ok(client.put("/v1/agents/enabled", json={"enabled": True}))
    ids = []
    for n in range(3):
        run = await _ok(client.post("/v1/runs", json={"request": f"number {n}"}), 202)
        assert (run["state"], run["originKind"], run["currentAgent"]) == ("queued", "typed", None)
        ids.insert(0, run["id"])
    await _error(client.post("/v1/runs", json={"request": "four"}), 409, "queue_full")
    await _error(client.post("/v1/runs", json={"request": "  "}), 400, "invalid_request")

    page = await _ok(client.get("/v1/runs?limit=2&state=queued"))
    rest = await _ok(client.get("/v1/runs", params={"limit": 2, "cursor": page["nextCursor"]}))
    assert [x["id"] for x in page["runs"] + rest["runs"]] == ids and rest["nextCursor"] is None
    await _error(client.get("/v1/runs?cursor=nonsense"), 400, "invalid_request")
    await _error(client.get("/v1/runs?state=odd"), 400, "invalid_request")


async def test_journal_cancel_and_unknown_runs(client, app):
    run_id = await _run(client, app)
    journal = await _ok(client.get(f"/v1/runs/{run_id}/journal"))
    assert [e["kind"] for e in journal["entries"]] == ["start", "state", "model_call"]
    assert journal["verified"] is True and journal["firstBadSeq"] is None
    async with app.state.store.pool.connection() as conn:
        await conn.execute("ALTER TABLE run_journal DISABLE TRIGGER USER")
        await conn.execute("UPDATE run_journal SET duration_ms = 1 WHERE kind = 'model_call'")
        await conn.commit()
    journal = await _ok(client.get(f"/v1/runs/{run_id}/journal"))
    assert journal["verified"] is False and journal["firstBadSeq"] == 3

    for _ in range(2):
        assert (await _ok(client.post(f"/v1/runs/{run_id}/cancel")))["state"] == "cancelled"
    for method, path in (("GET", ""), ("GET", "/journal"), ("GET", "/result"), ("POST", "/cancel")):
        for unknown in ("nope", "00000000-0000-0000-0000-000000000000"):
            await _error(client.request(method, f"/v1/runs/{unknown}{path}"), 404, "not_found")


async def test_a_result_is_returned_through_the_gate(client, app):
    run_id = await _run(client, app)
    await _error(client.get(f"/v1/runs/{run_id}/result"), 409, "conflict")
    await AgentStore.for_app(app).move_run(run_id, r.FINISHED,
                                           result="The library opens at nine. I set a reminder for you.")
    result = await _ok(client.get(f"/v1/runs/{run_id}/result"))
    assert [s["decision"] for s in result["sentences"]] == ["pass", "replace"] and result["policyVersion"]
    assert result["sentences"][0]["text"] == "The library opens at nine."
    assert "reminder" not in result["sentences"][1]["text"]             # no receipt, no claim
    await _error(client.post(f"/v1/runs/{run_id}/cancel"), 409, "conflict")


async def test_a_gate_that_fails_returns_none_of_the_result(client, app, monkeypatch):
    run_id = await _run(client, app)
    await AgentStore.for_app(app).move_run(run_id, r.FINISHED, result=f"The {MARKER} is here.")

    def broken(*_a, **_k):
        raise RuntimeError("down")

    monkeypatch.setattr("app.local.voice.adapters.gate_policy.CorePolicyGate.check", broken)
    assert MARKER not in (await client.get(f"/v1/runs/{run_id}/result")).text


# ── approvals ────────────────────────────────────────────────────────────────────────────


async def test_approve_and_decline(client, app):
    run_id = await _run(client, app)
    store = AgentStore.for_app(app)
    one, two, three = [await waiting_proposal(store, run_id) for _ in range(3)]
    listed = await _ok(client.get("/v1/approvals?state=waiting"))
    assert {a["id"] for a in listed["approvals"]} == {one.id, two.id, three.id}
    assert listed["approvals"][0]["readBack"] == one.read_back and "args" not in listed["approvals"][0]

    path = f"/v1/approvals/{one.id}/approve"
    await _error(client.post(path, json={"argsDigest": "0" * 64}), 409, "approval_mismatch")
    results = await asyncio.gather(*(client.post(path, json={"argsDigest": one.args_digest}) for _ in range(2)))
    assert sorted(x.status_code for x in results) == [200, 409]
    assert next(x for x in results if x.status_code == 409).json()["error"] == "approval_used"
    for _ in range(2):
        assert (await _ok(client.post(f"/v1/approvals/{two.id}/decline")))["state"] == "declined"
    await _ok(client.put("/v1/agents/researcher/tools/reminder.create", json={"blocked": True}))
    await _error(client.post(f"/v1/approvals/{three.id}/approve", json={"argsDigest": three.args_digest}),
                 409, "approval_void")
    await _error(client.post("/v1/approvals/nope/decline"), 404, "not_found")


async def test_a_list_closes_what_has_expired(client, app):
    run_id = await _run(client, app)
    p = await waiting_proposal(AgentStore.for_app(app), run_id, ttl=timedelta(0))
    assert (await _ok(client.get("/v1/approvals?state=waiting")))["approvals"] == []
    await _error(client.post(f"/v1/approvals/{p.id}/approve", json={"argsDigest": p.args_digest}),
                 409, "approval_expired")


# ── the product and the role ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["senior_care", "classroom", "ideascribe"])
async def test_agents_runs_and_approvals_are_refused_in_other_products(client, app, mode):
    from types import SimpleNamespace

    app.state.gate_policy = (SimpleNamespace(stamp=SimpleNamespace(mode=mode)) if mode == "ideascribe" else None)
    if mode != "ideascribe":
        app.state.profile = load_profile(mode)
    for method, path in AGENT_ROUTES:
        await _error(client.request(method, path, json={}), 403, "mode_not_allowed")
    async with app.state.store.pool.connection() as conn:
        assert (await (await conn.execute("SELECT count(*) FROM agent_settings")).fetchone())[0] == 0
    assert (await _ok(client.get("/v1/dashboard")))["agents"] == []
    await _ok(client.get("/v1/memory"))
    await _ok(client.get("/v1/traces/status"))


async def test_every_route_needs_the_token(authed_client):
    del authed_client.headers["Authorization"]
    for method, path in [*AGENT_ROUTES, ("GET", "/v1/dashboard"), ("GET", "/v1/memory"), ("GET", "/v1/memory/export"),
                         ("GET", "/v1/memory/grants"), ("DELETE", "/v1/memory/x"), ("GET", "/v1/traces/status")]:
        assert (await authed_client.request(method, path, json={})).status_code == 401, path


async def test_a_viewer_looks_and_changes_nothing(tenant_engine, keys):  # noqa: F811
    client, _app, as_user = tenant_engine
    as_user("viewer-uuid")                          # so its schema is dropped afterwards
    viewer = {"X-Identity-Token": keys.token("viewer-uuid", extra={"role": "viewer"})}
    for method, path in [*AGENT_ROUTES, ("PATCH", "/v1/memory/x"), ("DELETE", "/v1/memory/x"),
                         ("POST", "/v1/memory/x/confirm"), ("DELETE", "/v1/memory/grants/x")]:
        res = await client.request(method, path, headers=viewer, json={})
        assert (res.status_code == 403) == (method != "GET"), (method, path, res.text)


async def test_nothing_of_one_person_is_seen_or_changed_by_another(tenant_engine):  # noqa: F811
    client, app, as_user = tenant_engine
    ann, bob = as_user("ann-uuid"), as_user("bob-uuid")
    await _ok(client.put("/v1/agents/enabled", headers=ann, json={"enabled": True}))
    run = await _ok(client.post("/v1/runs", headers=ann, json={"request": MARKER}), 202)
    with tenancy.tenant_scope(tenancy.tenant_key("ann-uuid")):
        proposal = await waiting_proposal(AgentStore.for_app(app), run["id"])
        memory = MemoryStore.for_app(app)
        item = await memory.write(m.NewItem(scope="tenant", type="episodic", source_kind="turn", content=MARKER),
                                  flagged=False)
        grant = await memory.grant(grantor="coordinator", grantee="writer", agent="researcher",
                                   expires_at=datetime.now(UTC) + timedelta(hours=1))
    assert (await _ok(client.get("/v1/agents", headers=bob)))["enabled"] is False
    for path in ("/v1/runs", "/v1/approvals", "/v1/memory", "/v1/memory/grants", "/v1/memory/export",
                 "/v1/dashboard"):
        body = (await client.get(path, headers=bob)).text
        assert not any(x in body for x in (MARKER, run["id"], proposal.id, item.id, grant.id)), path
    for method, path in (("GET", f"/v1/runs/{run['id']}"), ("GET", f"/v1/runs/{run['id']}/journal"),
                         ("GET", f"/v1/runs/{run['id']}/result"), ("POST", f"/v1/runs/{run['id']}/cancel"),
                         ("POST", f"/v1/approvals/{proposal.id}/approve"),
                         ("POST", f"/v1/approvals/{proposal.id}/decline"), ("PATCH", f"/v1/memory/{item.id}"),
                         ("DELETE", f"/v1/memory/{item.id}"), ("POST", f"/v1/memory/{item.id}/confirm"),
                         ("DELETE", f"/v1/memory/grants/{grant.id}")):
        body = {"argsDigest": proposal.args_digest, "content": "x"}
        await _error(client.request(method, path, headers=bob, json=body), 404, "not_found")
    async with await psycopg.AsyncConnection.connect(_DB_URL) as conn:
        key = tenancy.tenant_key("ann-uuid")
        for table in ("agent_runs", "run_journal", "proposals", "memory_items", "memory_grants", "memory_events"):
            assert await (await conn.execute(f'SELECT DISTINCT tenant FROM "{key}".{table}')).fetchall() == [(key,)]


# ── memory ───────────────────────────────────────────────────────────────────────────────


async def test_the_owners_controls_over_memory(client, app):
    memory = MemoryStore.for_app(app)
    base = {"scope": "tenant", "type": "semantic", "subject": "home", "predicate": "city"}
    stated = await memory.write(m.NewItem(**base, content="Lives in Oslo", source_kind="turn"), flagged=False)
    await memory.write(m.NewItem(**base, content="Lives in Bergen", source_kind="mail", source_ref="m-1"),
                       flagged=False)
    listed = (await _ok(client.get("/v1/memory?state=quarantined")))["items"]
    assert [(i["content"], i["trust"], i["sourceKind"], i["sourceRef"]) for i in listed] == [
        ("Lives in Bergen", "external_untrusted", "mail", "m-1")]

    fixed = await _ok(client.patch(f"/v1/memory/{stated.id}", json={"content": "Lives in Molde"}))
    assert (fixed["trust"], fixed["supersedesId"]) == ("owner_asserted", stated.id)
    assert [v["content"] for v in fixed["versions"]] == ["Lives in Oslo"]
    await _error(client.patch(f"/v1/memory/{stated.id}", json={"content": "x"}), 409, "conflict")
    await _error(client.patch(f"/v1/memory/{fixed['id']}", json={"content": "  "}), 400, "invalid_request")

    confirmed = await _ok(client.post(f"/v1/memory/{listed[0]['id']}/confirm"))
    assert confirmed["state"] == "active" and len(confirmed["versions"]) == 2
    found = (await _ok(client.get("/v1/memory?q=bergen&scope=tenant&type=semantic")))["items"]
    assert [i["id"] for i in found] == [confirmed["id"]]

    page = await _ok(client.get("/v1/memory?limit=1"))
    assert (await _ok(client.get("/v1/memory", params={"cursor": page["nextCursor"]}))) == {
        "items": [], "nextCursor": None}

    export = await client.get("/v1/memory/export")
    assert "attachment" in export.headers["content-disposition"] and len(export.json()["items"]) == 3
    assert (await client.delete(f"/v1/memory/{confirmed['id']}")).status_code == 204
    await _error(client.delete(f"/v1/memory/{confirmed['id']}"), 404, "not_found")
    assert (await _ok(client.get("/v1/memory")))["items"] == []

    await memory.grant(grantor="coordinator", grantee="writer", agent="researcher",
                       expires_at=datetime.now(UTC) + timedelta(hours=1))
    (grant,) = (await _ok(client.get("/v1/memory/grants")))["grants"]
    assert (grant["grantee"], grant["agent"], grant["state"]) == ("writer", "researcher", "active")
    for _ in range(2):
        assert (await client.delete(f"/v1/memory/grants/{grant['id']}")).status_code == 204
    assert (await _ok(client.get("/v1/memory/grants")))["grants"][0]["state"] == "revoked"


async def test_a_conflict_names_what_it_contradicts_and_each_change_is_told(client, app):
    memory = MemoryStore.for_app(app)
    base = {"scope": "tenant", "type": "semantic", "subject": "home", "predicate": "city"}
    async with events.subscribe() as sub:
        stated = await memory.write(m.NewItem(**base, content="Lives in Oslo", source_kind="turn"), flagged=False)
        again = await memory.write(m.NewItem(**base, content="Lives in Oslo", source_kind="turn"), flagged=False)
        rival = await memory.write(m.NewItem(**base, content="Lives in Bergen", source_kind="agent"), flagged=False)
        items = {i["id"]: i for i in (await _ok(client.get("/v1/memory")))["items"]}
        assert items[rival.id]["conflictsWith"] == {"id": stated.id, "content": "Lives in Oslo"}
        assert items[stated.id]["conflictsWith"] is None and again.id == stated.id
        settled = await _ok(client.post(f"/v1/memory/{rival.id}/confirm"))
        assert (settled["state"], settled["conflictsWith"]) == ("active", None)
        fixed = await _ok(client.patch(f"/v1/memory/{rival.id}", json={"content": "Lives in Molde"}))
        assert (await client.delete(f"/v1/memory/{fixed['id']}")).status_code == 204
        got = [sub.get_nowait() for _ in range(sub.qsize())]
    assert [(e["type"], e["data"]) for e in got] == [
        ("memory.changed", {"itemId": i}) for i in (stated.id, rival.id, rival.id, fixed["id"], fixed["id"])]


# ── the dashboard and traces ─────────────────────────────────────────────────────────────


async def _tool_row(conn, call_id: str, status: str, at: datetime) -> None:
    await conn.execute(
        "INSERT INTO tool_calls (id, tool, status, duration_ms, called_at) VALUES (%s, 'web.search', %s, 5, %s)",
        (call_id, status, at.isoformat()))


async def test_the_dashboard_matches_seeded_rows(client, app):
    now = datetime.now(UTC)
    clock = type("C", (), {"now": now, "__call__": lambda self: self.now})()
    app.state.clock = clock
    store = AgentStore.for_app(app)
    await store.set_enabled(True)
    async with app.state.store.pool.connection() as conn:
        for call_id, status, age in (("a", "executed", 0), ("b", "failed", 0), ("c", "timed_out", 0),
                                     ("d", "executed", 0), ("old", "executed", 3)):     # d is a turn's own
            await _tool_row(conn, call_id, status, now - timedelta(days=age))
        await conn.commit()

    async def one(age_days: int, end: str, steps) -> str:
        clock.now = now - timedelta(days=age_days)
        run = await store.create_run("x", origin_kind="typed")
        await store.claim_next()
        for step in steps:
            await store.record_step(run.id, r.Step(**step))
        if end != r.RUNNING:
            await store.move_run(run.id, end)
        clock.now = now
        return run.id

    def model(agent, ms, outcome="ok"):
        return {"kind": r.MODEL_CALL, "agent": agent, "duration_ms": ms, "outcome": outcome}

    def tool(ref):
        return {"kind": r.TOOL_CALL, "agent": "researcher", "ref_kind": "tool_call", "ref_id": ref}

    await one(3, r.FINISHED, [model("researcher", 900), tool("old")])
    await one(0, r.FAILED, [model("researcher", 100), model("writer", 40, "failed"), tool("b"), tool("c")])
    active = await one(0, r.RUNNING, [model("researcher", 300), tool("a")])
    waiting = await waiting_proposal(store, active)
    declined = await waiting_proposal(store, active)
    await store.decline(declined.id)

    day = await _ok(client.get("/v1/dashboard"))
    agents = {a.pop("name"): a for a in day["agents"]}
    assert day["period"] == "24h" and list(agents)[0] == "coordinator"
    assert agents["researcher"] == {
        "runsByState": {"failed": 1, "running": 1}, "failures": 2, "p50Ms": 100, "p95Ms": 300,
        "toolCallsByStatus": {"executed": 1, "failed": 1, "timed_out": 1}}
    assert agents["writer"] == {"runsByState": {"failed": 1}, "toolCallsByStatus": {}, "failures": 1,
                                "p50Ms": 40, "p95Ms": 40}
    assert agents["reviewer"] == {"runsByState": {}, "toolCallsByStatus": {}, "failures": 0, "p50Ms": None,
                                  "p95Ms": None}
    assert day["totals"] == {
        "runsByState": {"failed": 1, "running": 1}, "failures": 3, "p50Ms": 100, "p95Ms": 300,
        "toolCallsByStatus": {"executed": 2, "failed": 1, "timed_out": 1}}
    assert (day["waitingApprovals"], day["activeRunId"]) == (1, active) and waiting.state == r.WAITING
    connected = {c["name"]: c["state"] for c in day["health"].pop("connectors")}
    assert set(connected) == {c.name for c in CONNECTORS} and connected["weather"] == "off"    # no network
    assert day["health"] == {"engine": "ok", "models": "ok", "missingModels": [], "search": "off", "traceViewer": "not_configured",
                             "backup": {"state": "off", "lastGoodAt": None, "lastCopyAt": None}}

    week = await _ok(client.get("/v1/dashboard?period=7d"))
    assert week["totals"]["runsByState"] == {"failed": 1, "running": 1, "finished": 1}
    assert week["totals"]["toolCallsByStatus"]["executed"] == 3 and week["totals"]["p95Ms"] == 900
    counts = {a["name"]: a["counts"] for a in (await _ok(client.get("/v1/agents")))["agents"]}
    assert counts["researcher"] == {"runs": 3, "toolCalls": 4, "failures": 2}
    await _error(client.get("/v1/dashboard?period=1y"), 400, "invalid_request")


async def test_trace_status_counts_the_stored_records(client, app):
    assert await _ok(client.get("/v1/traces/status")) == {
        "viewer": "not_configured", "stored": 0, "waiting": 0, "oldestAt": None}
    async with app.state.store.pool.connection() as conn:
        for n, exported in enumerate((None, None, datetime.now(UTC))):
            await conn.execute(
                "INSERT INTO trace_records (trace_id, span_id, name, kind, started_at, exported_at)"
                " VALUES ('t', %s, 'model', 'step', %s, %s)", (str(n), datetime(2026, 12, n + 1, tzinfo=UTC), exported))
        await conn.commit()
    status = await _ok(client.get("/v1/traces/status"))
    assert (status["stored"], status["waiting"]) == (3, 2)
    assert datetime.fromisoformat(status["oldestAt"]) == datetime(2026, 12, 1, tzinfo=UTC)


# ── events, logs, erase and export ───────────────────────────────────────────────────────


async def test_events_carry_identifiers_only_and_no_log_has_a_word(client, app, caplog):
    with caplog.at_level(logging.DEBUG):
        async with events.subscribe() as sub:
            run_id = await _run(client, app)
            store = AgentStore.for_app(app)
            one, two = await waiting_proposal(store, run_id), await waiting_proposal(store, run_id)
            await _ok(client.post(f"/v1/approvals/{one.id}/approve", json={"argsDigest": one.args_digest}))
            await _ok(client.post(f"/v1/approvals/{two.id}/decline"))
            await _ok(client.post("/v1/agents/writer/pause"))
            await store.move_run(run_id, r.FINISHED, result=f"The {MARKER}.")
            await _ok(client.get(f"/v1/runs/{run_id}/result"))
            got = [sub.get_nowait() for _ in range(sub.qsize())]
    allowed = {"agent.state": {"agent", "state"}, "run.state": {"runId", "state", "agent"},
               "approval.waiting": {"approvalId", "runId"}, "approval.decided": {"approvalId", "state"},
               "run.result": {"runId"}}
    assert {e["type"] for e in got} == set(allowed)
    for e in got:
        assert set(e["data"]) == allowed[e["type"]]
        event_schema.validate(e["type"], e["data"])
    assert MARKER not in json.dumps(got) and MARKER not in caplog.text


async def _fill(app) -> None:
    """At least one row in every table of migrations 029 to 033."""
    store, memory = AgentStore.for_app(app), MemoryStore.for_app(app)
    await store.set_enabled(True)
    run = await store.create_run(MARKER, origin_kind="typed")
    p = await waiting_proposal(store, run.id)
    await store.approve(p.id, args_digest=p.args_digest, tool_version=in_force)
    await store.set_agent_state("writer", r.AGENT_PAUSED)
    await store.set_tool_blocked("researcher", "web.search", True)
    await memory.write(m.NewItem(scope="tenant", type="episodic", source_kind="turn", content=MARKER), flagged=False)
    await memory.grant(grantor="coordinator", grantee="writer", agent="researcher",
                       expires_at=datetime.now(UTC) + timedelta(hours=1))
    await memory.note_use(m.Use(agent="writer", looked=True, rule="personal"))
    async with app.state.store.pool.connection() as conn:
        await conn.execute("INSERT INTO trace_records (trace_id, span_id, name, kind, started_at)"
                           " VALUES ('t', 's', 'model', 'step', now())")
        await conn.execute("INSERT INTO eval_results (suite, model, instructions_version, passed, at)"
                           " VALUES ('s', 'm', '1', true, now())")
        await conn.commit()


async def _counts(app) -> dict[str, int]:
    async with app.state.store.pool.connection() as conn:
        return {t: (await (await conn.execute(f"SELECT count(*) FROM {t}")).fetchone())[0] for t in NEW_TABLES}


async def test_export_holds_and_erase_empties_every_new_table(client, app):
    await _fill(app)
    before = await _counts(app)
    assert all(before.values()), before
    archive = await client.get("/v1/data/export", headers={"X-Confirm": "export"})
    with tarfile.open(fileobj=io.BytesIO(archive.content), mode="r:gz") as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
        assert MARKER in tar.extractfile("tables/memory_items.jsonl").read().decode()
    assert {t: manifest["counts"].get(t) for t in NEW_TABLES} == before
    assert (await client.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    assert set((await _counts(app)).values()) == {0}


async def test_erase_with_isolation_on_drops_them_with_the_schema(tenant_engine):  # noqa: F811
    client, app, as_user = tenant_engine
    me, key = as_user("erase-agents-uuid"), tenancy.tenant_key("erase-agents-uuid")
    with tenancy.tenant_scope(key):
        await _fill(app)
    assert (await client.delete("/v1/data", headers={**me, "X-Confirm": "delete-all"})).status_code == 204
    with tenancy.tenant_scope(key):
        assert set((await _counts(app)).values()) == {0}


def test_the_test_tool_is_a_write_that_asks():
    assert (REMINDER.side_effect, REMINDER.confirm) == ("write", "ask")
