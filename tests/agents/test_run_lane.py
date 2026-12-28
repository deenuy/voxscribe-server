"""The run lane: restarts, pause, cancel, delivery, tenants and products (VOX-AGT-001, 009 and 010)."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.local import tenancy
from app.local.agents import delivery, graph, team, turns
from app.local.agents import records as r
from app.local.agents import state as s
from app.local.agents.port import agent_runner
from app.local.agents.verify import verify
from app.local.voice.replying import replying
from tests.agents.run_fakes import MAIL_TOOLS, MARKER, Engine, engine
from tests.agents.test_run_approvals import HAND, SEARCH, _answer, _waiting
from tests.test_tenancy import keys, tenant_engine  # noqa: F401 - fixtures

ANSWERS = ("One mail came.", "One mail came today.")


async def _killed_after(eng, monkeypatch, steps: int) -> None:
    """Run until `steps` steps were saved, then stop dead."""
    real, taken, reached = team.Team.step, 0, asyncio.Event()

    async def step(self, name, state):
        nonlocal taken
        if taken == steps:
            reached.set()
            await asyncio.Event().wait()            # the lane is stopped while it hangs here
        taken += 1
        return await real(self, name, state)

    monkeypatch.setattr(team.Team, "step", step)
    await asyncio.wait_for(reached.wait(), 30)
    await eng.lane.stop()
    monkeypatch.setattr(team.Team, "step", real)


def _restart(eng) -> None:
    """A new lane over the same rows, as the next start of the engine makes it."""
    from app.local.agents.lane import RunLane

    old = eng.lane
    eng.app.state.agent_runner = RunLane(eng.app, old.limits, model=old._model)


# ── restarts ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("steps", range(6))
async def test_a_run_goes_on_after_a_kill_between_any_two_steps(eng, monkeypatch, steps):
    eng.tools(*MAIL_TOOLS, results={"mail.search": "id m1"})
    await eng.passed("researcher")
    eng.model(HAND, SEARCH, *ANSWERS)
    await eng.store.set_enabled(True)
    run = await eng.store.create_run("which mails came today", origin_kind="typed")
    eng.lane.notify(run.id)
    await _killed_after(eng, monkeypatch, steps)
    assert (await eng.store.run(run.id)).state == r.RUNNING
    _restart(eng)
    run = await eng.go_on(run.id)
    assert (run.state, run.result) == (r.FINISHED, ANSWERS[1])
    kinds = await eng.kinds(run.id)
    assert kinds.count("tool_call") == 1 and kinds.count("handoff") == 1 and len(eng.calls) == 1
    assert await verify(eng.app.state.store.pool, run.id) is None


async def test_a_read_that_was_under_way_is_one_record_and_one_row(eng, monkeypatch):
    """Killed after the journal record and the row, before the state was saved."""
    from app.local.agents.saved import SavedStates

    eng.tools(*MAIL_TOOLS, results={"mail.search": "id m1"})
    await eng.passed("researcher")
    eng.model(HAND, SEARCH, *ANSWERS)
    real, reached = SavedStates.save, asyncio.Event()

    async def save(self, run_id, state):
        if state.notes:
            reached.set()
            await asyncio.Event().wait()
        await real(self, run_id, state)

    monkeypatch.setattr(SavedStates, "save", save)
    await eng.store.set_enabled(True)
    run = await eng.store.create_run("which mails came today", origin_kind="typed")
    eng.lane.notify(run.id)
    await asyncio.wait_for(reached.wait(), 30)
    await eng.lane.stop()
    monkeypatch.setattr(SavedStates, "save", real)
    _restart(eng)
    run = await eng.go_on(run.id)
    assert run.state == r.FINISHED and (await eng.kinds(run.id)).count("tool_call") == 1
    assert len(await eng.tool_rows(run.id)) == 1 and await verify(eng.app.state.store.pool, run.id) is None


async def test_a_proposal_survives_a_restart_and_runs_only_after_a_yes(eng):
    run, _ = await _waiting(eng)
    await eng.lane.stop()
    _restart(eng)
    assert (await eng.go_on(run.id)).state == r.WAITING_APPROVAL
    [p] = await eng.store.proposals(state=r.WAITING)
    assert [c[0] for c in eng.calls] == ["mail.search"]
    assert (await _answer(eng, p)).result == "Those are archived now."


async def test_a_change_whose_outcome_is_unknown_is_not_claimed_and_not_run_again(eng):
    run, _ = await _waiting(eng)
    [p] = await eng.store.proposals()
    await eng.store.approve(p.id, args_digest=p.args_digest, tool_version=lambda x: x.tool_version)
    # The approval was taken and the engine died before it knew how the call ended.
    await eng.store.take_approval(run.id, "researcher", p.tool, p.tool_version, p.args_digest)
    run = await eng.go_on(run.id)
    assert (run.state, run.result) == (r.FINISHED, team.CHANGE_UNSURE) and len(eng.calls) == 1


async def test_a_run_the_engine_was_away_from_for_too_long_fails(eng, monkeypatch):
    eng.model(HAND, *ANSWERS)
    await eng.store.set_enabled(True)
    run = await eng.store.create_run("a line about lamps", origin_kind="typed")
    eng.lane.notify(run.id)
    await _killed_after(eng, monkeypatch, 1)
    eng.forward(hours=1)
    _restart(eng)
    run = await eng.go_on(run.id)
    assert (run.state, run.limit_hit) == (r.FAILED, "seconds")
    given = await delivery.result(eng.app, run)
    assert [x.text for x in given.sentences] == [delivery.ENDED_LINES[r.FAILED]]


@pytest.mark.parametrize("bad", [
    {"lc": 1, "type": "constructor", "id": ["os", "system"], "kwargs": {}}, [], "x", {"next": "end"},
    {**json.loads(s.encode(s.RunState("coordinator", "coordinator", "x"))), "next": 5},
    {**json.loads(s.encode(s.RunState("coordinator", "coordinator", "x"))), "notes": [{"__reduce__": "os.system"}]},
])
async def test_saved_state_that_is_not_the_engines_is_not_used(eng, bad):
    run, _ = await _waiting(eng)
    async with eng.app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE run_states SET state = %s WHERE run_id = %s", (json.dumps(bad), run.id))
        await conn.commit()
    run = await eng.go_on(run.id)
    assert (run.state, run.error_code) == (r.FAILED, "state_unreadable") and len(eng.calls) == 1


async def test_saved_state_is_removed_after_seven_days(eng):
    eng.model("Lamps glow.")
    run = await eng.ask("a line about lamps")
    assert await eng.saved.load(run.id) is not None and await eng.saved.purge() == 0
    eng.forward(days=7)
    assert await eng.saved.purge() == 1 and await eng.saved.load(run.id) is None


# ── cancel, pause, stop ──────────────────────────────────────────────────────


async def _held(eng, *replies):
    """A run that waits for its model."""
    model = eng.model(*replies)
    model.go = asyncio.Event()
    await eng.store.set_enabled(True)
    run = await eng.store.create_run("a line about lamps", origin_kind="typed")
    eng.lane.notify(run.id)
    await asyncio.wait_for(model.started.wait(), 5)
    return run, model


async def test_cancel_stops_a_run_that_waits_for_its_model(eng):
    run, model = await _held(eng, "never said")
    await eng.store.move_run(run.id, r.CANCELLED)
    run = await eng.go_on(run.id)
    assert run.state == r.CANCELLED and "model_call" not in await eng.kinds(run.id)
    [given] = (await delivery.result(eng.app, run)).sentences
    assert given.text == delivery.ENDED_LINES[r.CANCELLED]


async def test_a_paused_role_takes_no_step_until_it_is_resumed(eng):
    run, model = await _held(eng, "Lamps glow.")
    await eng.store.set_agent_state("coordinator", r.AGENT_PAUSED)
    run = await eng.go_on(run.id)
    before = await eng.kinds(run.id)
    assert run.state == r.PAUSED and "model_call" not in before
    eng.forward(hours=3)                                    # paused time does not count either
    model.go.set()
    assert (await eng.go_on(run.id)).state == r.PAUSED and await eng.kinds(run.id) == before
    await eng.store.set_agent_state("coordinator", r.AGENT_RUNNING)
    assert (await eng.go_on(run.id)).result == "Lamps glow."


async def test_stopping_a_role_ends_the_run_it_works_on(eng):
    run, _ = await _held(eng, "never said")
    ended = await eng.store.set_agent_state("coordinator", r.AGENT_STOPPED, ends=lambda _run: True)
    assert ended == [run.id] and (await eng.go_on(run.id)).error_code == "agent_stopped"


async def test_work_is_not_given_to_a_stopped_role(eng):
    await eng.store.set_agent_state("writer", r.AGENT_STOPPED)
    eng.model({"hand_to": "writer", "task": "x"}, "I could not have it written.")
    run = await eng.ask("a line about lamps")
    assert ("handoff", "coordinator", "refused.agent_stopped") in await eng.journal(run.id)


async def test_no_model_call_starts_while_a_reply_is_being_made(eng):
    model = eng.model("Lamps glow.")
    await eng.store.set_enabled(True)
    with replying():
        run = await eng.store.create_run("a line about lamps", origin_kind="typed")
        eng.lane.notify(run.id)
        await asyncio.sleep(0.4)
        assert model.prompts == []
    assert (await eng.go_on(run.id)).result == "Lamps glow."


async def test_one_run_at_a_time_and_three_in_the_queue(eng):
    run, model = await _held(eng, "One.", "Two.", "Three.", "Four.")
    more = []
    for n in range(3):
        eng.forward(seconds=1)
        more.append(await eng.store.create_run(f"line {n}", origin_kind="typed"))
    with pytest.raises(r.NotAllowed):
        await eng.store.create_run("a fifth", origin_kind="typed")
    eng.lane.notify(None)
    await asyncio.sleep(0.1)
    assert [x.state for x in await eng.store.open_runs()] == ["running", "queued", "queued", "queued"]
    model.go.set()
    await asyncio.wait_for(eng.lane.settle(), 20)
    assert [(await eng.store.run(x.id)).result for x in [run, *more]] == ["One.", "Two.", "Three.", "Four."]


# ── delivery ─────────────────────────────────────────────────────────────────


class Host:
    """The voice host as delivery sees it."""

    def __init__(self, session: str | None, spoken: bool = True) -> None:
        self.session, self.spoken, self.said, self.ports = session, spoken, [], None

    def snapshot(self):
        return {"meeting_id": self.session}

    async def speak_initiated(self, u):
        await asyncio.sleep(0.05)
        self.said.append(u.line)
        return SimpleNamespace(spoken=self.spoken and bool(u.line), reason="spoken")


async def test_a_result_is_said_once_in_the_conversation_that_asked(eng):
    host = eng.app.state.voice_host = Host("s1")
    eng.model("Lamps glow. They hum. They dim. They rest.")
    run = await eng.ask("a line about lamps", origin_kind="turn", session_id="s1")
    # A turn's request with no better tool is a web search by rule, which privacy refuses here.
    assert len(host.said) == 1 and host.said[0].startswith("You asked: a line about lamps. I can't look that up")
    assert run.state == r.DELIVERED and "delivery" in await eng.kinds(run.id)
    assert not (await delivery.result(eng.app, run)).first
    assert await verify(eng.app.state.store.pool, run.id) is None
    eng.app.state.voice_host = None


@pytest.mark.parametrize("session, quiet", [(None, False), ("another", False), ("s1", True)])
async def test_nothing_is_said_with_no_conversation_open_or_in_quiet_hours(eng, monkeypatch, session, quiet):
    host = eng.app.state.voice_host = Host(session)
    monkeypatch.setattr(delivery, "_quiet_hours", lambda *_a: quiet)
    run = await eng.ask("a line about lamps", origin_kind="turn", session_id="s1")
    assert host.said == [] and run.state == r.FINISHED
    assert (await delivery.result(eng.app, run)).first
    eng.app.state.voice_host = None


async def test_a_conversation_that_closes_meanwhile_is_not_spoken_into(eng):
    host = Host("s1")
    eng.app.state.voice_host = host
    run = SimpleNamespace(id="x", session_id="s1")
    waiting = delivery._WhileOpen(eng.app, run, None, "Lamps glow.")
    assert waiting.line == "Lamps glow." and waiting.neutral
    host.session = None
    assert waiting.line == "" and waiting.neutral is None
    eng.app.state.voice_host = None


async def test_two_who_ask_at_once_and_one_is_first(eng):
    eng.model("Lamps glow.")
    run = await eng.ask("a line about lamps")
    given = await asyncio.gather(*(delivery.result(eng.app, run) for _ in range(4)))
    assert sum(g.first for g in given) == 1 and {g.sentences[0].text for g in given} == {"Lamps glow."}
    assert (await eng.kinds(run.id)).count("delivery") == 1


async def test_a_gate_or_a_ledger_that_fails_gives_nothing_and_leaves_it_undelivered(eng, monkeypatch):
    eng.model(f"The {MARKER} glows.")
    run = await eng.ask("a line about lamps")
    for what in ("app.local.voice.adapters.gate_policy.CorePolicyGate.check", "app.local.agents.delivery.record_clauses"):
        with monkeypatch.context() as m:
            m.setattr(what, lambda *_a, **_k: 1 / 0)
            given = await delivery.result(eng.app, run)
        assert not given.first and MARKER not in given.sentences[0].text
    assert (await eng.store.run(run.id)).state == r.FINISHED and (await delivery.result(eng.app, run)).first


async def test_a_finished_run_sends_an_event_with_no_content(eng, published_events):
    seen = published_events
    eng.model(f"The {MARKER} glows.")
    run = await eng.ask(f"a line about the {MARKER}")
    assert ("run.result", {"runId": run.id}) in seen and MARKER not in str(seen)


# ── what a turn may do ───────────────────────────────────────────────────────


async def test_a_turn_hands_over_and_does_not_wait(eng):
    loop = asyncio.get_running_loop()
    await eng.store.set_enabled(True)
    started = loop.time()
    taken = await turns.hand_over(eng.app, "work out 18 percent of 240 and split it three ways", session_id="s1", turn_id="t1")
    assert loop.time() - started < 0.15 and taken.run_id
    await eng.lane.settle()
    waiting = await turns.waiting(eng.app)
    assert waiting.sentences == ("You asked: work out 18 percent of 240 and split it three ways.", "That's 43.2.",
                                 "Split 3 ways, that's 14.4.")
    assert (await turns.waiting(eng.app)).sentences == ()


async def test_a_turn_is_told_at_once_why_not(eng):
    await eng.store.set_enabled(True)
    taken = await turns.hand_over(eng.app, "search the web for lamps", session_id="s1", turn_id="t1")
    assert taken.run_id is None and "privacy" in taken.line and await eng.store.runs() == []


async def test_with_runs_off_a_turn_goes_the_old_way(eng):
    assert await turns.hand_over(eng.app, "search the web for lamps", session_id="s1", turn_id="t1") is None
    assert not await turns.cancel_newest(eng.app) and await turns.waiting(eng.app) == turns.Waiting()


@pytest.mark.parametrize("words, run", [
    ("how are you", False), ("what time is it", False), ("what is 18 percent of 240", False),
    ("work out 18 percent of 240 and split it three ways", True), ("find a book about tides in my library", True)])
def test_which_words_are_a_runs_work(words, run):
    assert turns.asks_for_run(words) is run


async def test_cancel_and_another_person_end_open_runs(eng):
    run, _ = await _held(eng, "never said")
    assert await turns.cancel_newest(eng.app)
    assert (await eng.go_on(run.id)).state == r.CANCELLED
    await eng.store.set_enabled(False)
    await eng.store.set_enabled(True)
    await eng.store.set_agent_state("coordinator", r.AGENT_PAUSED)
    mine = await eng.store.create_run("x", origin_kind="turn")
    typed = await eng.store.create_run("y", origin_kind="typed")
    await turns.forget(eng.app)
    assert [(await eng.store.run(x.id)).state for x in (mine, typed)] == [r.CANCELLED, r.QUEUED]


# ── tenants, products, settings ──────────────────────────────────────────────


async def test_two_tenants_runs_touch_nothing_of_each_other(tenant_engine):  # noqa: F811
    from app.local.agents.budgets import Limits
    from app.local.agents.lane import RunLane

    client, app, as_user = tenant_engine
    app.state.agent_runner = RunLane(app, Limits(tokens=100_000))
    eng = Engine(app)
    eng.tools(*MAIL_TOOLS)
    eng.model(lambda m: f"Answer to {m[1]['content']}.", forever=True)
    runs = {}
    for user in ("ana", "ben"):
        head = as_user(user)
        await client.put("/v1/agents/enabled", json={"enabled": True}, headers=head)
        runs[user] = (await client.post("/v1/runs", json={"request": f"a line for {user}"}, headers=head)).json()["id"]
    await asyncio.wait_for(eng.lane.settle(), 20)
    for user, other in (("ana", "ben"), ("ben", "ana")):
        head = as_user(user)
        result = (await client.get(f"/v1/runs/{runs[user]}/result", headers=head)).json()
        assert result["sentences"][0]["text"] == f"Answer to a line for {user}."
        assert (await client.get(f"/v1/runs/{runs[other]}", headers=head)).status_code == 404
        with tenancy.tenant_scope(tenancy.tenant_key(user)):
            for table in ("agent_runs", "run_journal", "run_states", "gate_records"):
                rows = await eng.rows(f"SELECT row_to_json(x)::text FROM {table} x")
                assert rows and runs[other] not in str(rows)
            assert await eng.rows("SELECT DISTINCT tenant FROM run_states") == [(tenancy.tenant_key(user),)]
            assert await verify(app.state.store.pool, runs[user]) is None
    await app.state.agent_runner.stop()


async def test_erase_stops_the_run_and_leaves_nothing(eng):
    run, model = await _held(eng, "never said")
    async with eng.lane.erasing(None):
        assert eng.lane._workers[None].task.done()
        eng.lane.notify(run.id)
        assert eng.lane._workers[None].task.done()          # held until the erase is over
    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=eng.app), base_url="http://test") as client:
        assert (await client.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    for table in ("agent_runs", "run_journal", "run_states"):
        assert await eng.rows(f"SELECT count(*) FROM {table}") == [(0,)]


async def test_an_engine_with_pretend_models_runs_nothing(client):
    assert not (await client.get("/v1/agents")).json()["available"]


def test_a_real_personal_engine_has_a_lane_with_the_default_limits():
    from types import SimpleNamespace as Some

    from app.local.agents.budgets import Limits
    from app.local.agents.lane import RunLane
    from app.local.app import _agent_runner
    from app.local.config import Config

    app = Some(state=Some(profile=Some(mode="personal"), settings=Config()))
    runner = _agent_runner(app, app.state.settings)
    assert isinstance(runner, RunLane) and runner.limits == Limits() and runner.unavailable_reason is None


@pytest.mark.parametrize("mode", ["senior_care", "classroom"])
async def test_limits_in_a_product_with_no_runs_stop_the_engine(throwaway_schema, throwaway_data_dir, monkeypatch, tmp_path, mode):
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"mode: {mode}\n")
    monkeypatch.setenv("VOXSCRIBE_PROFILE", str(profile))
    with pytest.raises(RuntimeError, match="run_limits"):
        async with engine(throwaway_schema, throwaway_data_dir):
            pass


async def test_ideascribe_has_no_lane(throwaway_schema, throwaway_data_dir, monkeypatch, tmp_path):
    profile = tmp_path / "profile.yaml"
    profile.write_text("mode: ideascribe\n")
    monkeypatch.setenv("VOXSCRIBE_PROFILE", str(profile))
    async with engine(throwaway_schema, throwaway_data_dir) as eng:
        assert agent_runner(eng.app).unavailable_reason and not await turns.runs_here(eng.app)
        assert await turns.hand_over(eng.app, "search for lamps", session_id=None, turn_id=None) is None


async def test_every_step_of_the_graph_is_a_step_of_the_team(eng):
    assert set(graph.EDGES) == {*eng.app.state.agent_roles, s.TOOL, s.APPROVAL}


async def test_a_journal_that_was_altered_or_lacks_a_row_is_found(eng):
    run, _ = await _waiting(eng)
    [p] = await eng.store.proposals()
    run = await _answer(eng, p)
    pool = eng.app.state.store.pool
    assert await verify(pool, run.id) is None
    async with pool.connection() as conn:
        await conn.execute("UPDATE proposals SET args_digest = 'other'")
        await conn.commit()
    assert (await verify(pool, run.id)).code == "approval"
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM tool_calls WHERE tool = 'mail.search'")
        await conn.commit()
    assert (await verify(pool, run.id)).code == "tool_row"
    async with pool.connection() as conn:
        await conn.execute("ALTER TABLE run_journal DISABLE TRIGGER ALL")
        await conn.execute("UPDATE run_journal SET outcome = 'ok' WHERE seq = 2")
        await conn.commit()
    problem = await verify(pool, run.id)
    assert (problem.seq, problem.code) == (2, "chain")
