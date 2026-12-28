"""Every caller of a model leaves a row, however the call ends, and no row holds a word (docs/usage.md)."""
from __future__ import annotations

import asyncio
import json
import logging
import statistics
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest

from app.local import finalize, llm_adapter, retention, tenancy
from app.local.agents.models import LocalModel, ModelFailed
from app.local.config import Config
from app.local.memory_store import service, upkeep
from app.local.observability import spans
from app.local.observability import store as trace_store
from app.local.usage import meter, store
from app.local.usage.features import doing
from app.local.usage.ledger import Ledger, NoLedger, ledger
from app.local.usage.meter import Call
from app.local.usage.rates import Card
from tests.conftest import make_app
from tests.test_chat_grounding import ask, seed_scribe
from tests.test_client_turns import say
from tests.usage.conftest import MARKER, Pretend

OUTSIDE = {"name": "ollama:big:cloud"}
WORDS = f"We agreed that Dana will send the {MARKER} budget to the board by Friday and that the launch moves to March so the team can test."


def row(**changes) -> meter.Row:
    return meter.Row(**{**dict(
        id=str(uuid.uuid4()), at=datetime.now(UTC), tenant=None, provider="ollama", model="gemma4:12b", feature="reply", kind="chat",
        own_machine=True, tokens_in=100, tokens_out=10, tokens_cached=None, estimated=False, duration_ms=1000, status="ok",
        error_code=None, rate_version="local-1", cost_micros=0, currency=None, trace_id=None, turn_id=None, run_id=None), **changes})


def through(says="Fine.", **options) -> tuple[Pretend, meter.MeteredLLM]:
    inner = Pretend(says, **options)
    return inner, meter.metered({"llm": inner})["llm"]


# ── every caller ─────────────────────────────────────────────────────────────


async def test_a_reply_is_metered_and_agrees_with_its_trace(running, server, written):
    app, http = running
    answer = await say(http, f"tell me about {MARKER}")
    [found] = [r for r in await written(app) if r.kind == "chat"]
    assert (found.feature, found.provider, found.model, found.own_machine) == ("reply", "ollama", "llama3.2", True)
    assert (found.tokens_in, found.tokens_out, found.estimated, found.status) == (812, 5, False, "ok")
    assert (found.cost_micros, found.rate_version, found.turn_id) == (0, "local-1", answer["turnId"])
    await app.state.tracer.flush()
    [step] = [s for s in await trace_store.trace(app.state.store.pool, found.trace_id) if s.kind == "model_call"]
    assert found.trace_id == spans.trace_id(answer["turnId"])
    assert {"tokens_in": 812, "tokens_out": 5, "model": "llama3.2", "estimated": False}.items() <= step.attributes.items()
    assert (step.duration_ms, step.status) == (found.duration_ms, found.status)


async def test_an_answer_from_the_web_is_counted_as_one(running, server, written, monkeypatch):
    from app.local.tools import web_search

    async def search(_query):
        return f"1. {MARKER}: The tower is tall. (https://example.org/x)"

    monkeypatch.setattr(web_search, "search", search)
    app, http = running
    assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
    await say(http, f"look up the {MARKER} tower")
    assert "web_search" in {r.feature for r in await written(app)}


async def test_what_follows_a_recording_is_told_apart(running, written):
    app, _http = running
    app.state.providers["llm"] = through([
        {"overview": f"The {MARKER} budget goes to the board.", "details": []}, {"title": f"{MARKER} budget"},
        {"tasks": [{"title": f"Send the {MARKER} budget", "detail": None, "owner": "Dana", "dueDate": None}]}])[1]
    meeting = await seed_scribe(app.state.store.pool, WORDS)
    await finalize.finalize_meeting(app, meeting)
    found = [r for r in await written(app) if r.kind == "chat"]
    assert sorted(r.feature for r in found) == ["summary", "tasks", "title"]
    assert all(r.estimated and r.tokens_in > 10 and r.tokens_out > 0 and r.model == "gemma4:e4b" for r in found)


async def test_a_question_about_a_recording_is_metered_on_its_worker_thread(running, written):
    app, http = running
    app.state.providers["llm_provider"] = through(f"The {MARKER} is Friday.")[1]
    meeting = await seed_scribe(app.state.store.pool, WORDS)
    await ask(http, {}, {"meetingId": meeting}, f"When is the {MARKER} budget due?")
    [found] = [r for r in await written(app) if r.kind == "chat"]
    assert (found.feature, found.status) == ("ask", "ok")


async def test_reading_a_document_and_memory_are_metered_as_embeddings(running, written, tmp_path):
    app, http = running
    file = tmp_path / "notes.txt"
    file.write_text(f"The {MARKER} garden needs water. " * 40)
    source = (await http.post("/v1/sources", json={"kind": "file", "uri": str(file), "name": MARKER})).json()
    for _ in range(100):
        if any(r.feature == "reading" for r in await written(app)):
            break
        await asyncio.sleep(0.1)
    await say(http, f"Remember that the {MARKER} class is on Tuesday")
    await service.settle(app)
    found = {r.feature: r for r in await written(app) if r.kind == "embedding"}
    assert {"reading", "memory"} <= set(found), source
    assert found["reading"].estimated and found["reading"].tokens_out == 0 and found["reading"].tokens_in > 100


async def test_the_nightly_work_on_memory_is_metered(app, written):
    from app.local.memory_store.store import MemoryStore
    from tests.memory.test_memory_behaviour import item

    inner, app.state.providers["llm"] = through({"facts": []})
    await MemoryStore.for_app(app).write(item(f"Ann went to the {MARKER}"), flagged=False)
    await upkeep.consolidate(app)
    assert inner.asked == 1 and [r.feature for r in await written(app) if r.kind == "chat"] == ["memory_upkeep"]


def run_model(answer) -> LocalModel:
    model = LocalModel(Config(voice_reply_model="llama3.2"))
    model.transport = httpx.MockTransport(answer)
    return model


async def test_the_models_of_a_run_are_metered_with_the_servers_counts(app, written):
    run = str(uuid.uuid4())
    from app.local.observability import trace as traces

    async def answer(_request):
        return httpx.Response(200, json={"message": {"content": MARKER}, "prompt_eval_count": 300, "eval_count": 20})

    with traces.running(app, run):
        done = await run_model(answer).complete("gemma4:12b", [{"role": "user", "content": MARKER}], max_tokens=10, timeout_s=5)
    [found] = await written(app)
    assert (found.feature, found.run_id and str(found.run_id), found.estimated) == ("background_run", run, False)
    assert (found.tokens_in, found.tokens_out) == (done.tokens_in, done.tokens_out) == (300, 20)
    await app.state.tracer.flush()          # the run writes its own step, so the call must not write a second one
    assert await trace_store.trace(app.state.store.pool, spans.trace_id(run)) == []


async def test_a_caller_that_names_nothing_is_counted_as_other(app, written):
    await asyncio.to_thread(through()[1].complete, "system", "prompt")
    assert [r.feature for r in await written(app)] == ["other"]


# ── how a call can end ───────────────────────────────────────────────────────


@pytest.mark.parametrize(("error", "code"), [(httpx.ConnectError(MARKER), "unreachable"), (httpx.ReadTimeout(MARKER), "timed_out")])
async def test_a_reply_that_fails_is_a_row(app, server, written, error, code):
    server.error = error
    with pytest.raises((RuntimeError, httpx.HTTPError)):
        [_ async for _ in llm_adapter.stream_reply(MARKER)]
    [found] = await written(app)
    assert (found.status, found.error_code, found.tokens_out) == ("failed", code, 0)
    assert (found.tokens_in > 0) == (code == "timed_out")       # a server that was never reached read nothing


async def test_a_server_that_says_no_is_a_row_with_its_status(app, server, written):
    server.status = 503
    with pytest.raises(RuntimeError):
        [_ async for _ in llm_adapter.stream_reply(MARKER)]
    assert [(r.status, r.error_code) for r in await written(app)] == [("failed", "status_503")]


async def test_a_reply_that_is_stopped_half_way_is_a_row_and_an_estimate(app, server, written):
    server.lines = [{"message": {"content": "12345678"}}] * 5 + server.lines
    words = llm_adapter.stream_reply(MARKER * 4)
    async for _ in words:
        break
    await words.aclose()
    [found] = await written(app)
    assert (found.status, found.error_code, found.estimated, found.tokens_out) == ("stopped", None, True, 2)
    assert found.tokens_in > 10


async def test_a_call_that_is_cancelled_is_stopped_and_one_out_of_time_has_timed_out(app, written):
    async def never(_request):
        await asyncio.sleep(30)

    async def asked(timeout_s: float, patience_s: float) -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(patience_s):
                await run_model(never).complete("gemma4:12b", [{"role": "user", "content": MARKER}], max_tokens=10, timeout_s=timeout_s)

    await asked(20, 0.05)
    await asked(0.1, 0.1)
    assert [(r.status, r.error_code) for r in await written(app)] == [("failed", "timed_out"), ("stopped", None)]


async def test_a_run_whose_model_is_not_there_is_a_row(app, written):
    async def missing(_request):
        return httpx.Response(404)

    with pytest.raises(ModelFailed):
        await run_model(missing).complete("gemma4:12b", [{"role": "user", "content": MARKER}], max_tokens=10, timeout_s=5)
    assert [(r.status, r.error_code) for r in await written(app)] == [("failed", "not_installed")]


async def test_a_failure_on_a_worker_thread_is_a_row_without_its_text(app, written):
    _, llm = through(ConnectionError(f"{MARKER} refused"))
    with pytest.raises(ConnectionError):
        await asyncio.to_thread(llm.complete, MARKER, MARKER)
    assert [(r.status, r.error_code) for r in await written(app)] == [("failed", "unreachable")]


# ── no word of anybody ───────────────────────────────────────────────────────


async def test_no_word_is_in_a_row_a_log_or_a_file(running, server, written, caplog):
    app, http = running
    caplog.set_level(logging.DEBUG)
    app.state.providers["llm_provider"] = through(f"The {MARKER} is Friday.")[1]
    meeting = await seed_scribe(app.state.store.pool, WORDS)
    await say(http, f"tell me about {MARKER}")
    await say(http, f"Remember that the {MARKER} class is on Tuesday")
    await ask(http, {}, {"meetingId": meeting}, f"When is the {MARKER} budget due?")
    broken = through(RuntimeError(MARKER), name=f"ollama:{MARKER} said a person")[1]
    with pytest.raises(RuntimeError):
        await asyncio.to_thread(broken.complete, MARKER, MARKER)
    await service.settle(app)
    rows = await written(app)
    assert len(rows) >= 4 and MARKER not in str(rows)
    assert {r.model for r in rows if r.status == "failed"} == {"unknown"}       # a name that is a sentence is no name
    for kind in ("calls", "days"):
        assert MARKER not in (await http.get(f"/v1/usage/export?rows={kind}")).text
    assert MARKER not in (await http.get("/v1/usage")).text + (await http.get("/v1/usage/calls")).text
    assert not [r for r in caplog.records if r.name.startswith(("app.local.usage", "app.local.observability")) and MARKER in r.getMessage()]


# ── never slower, never broken ───────────────────────────────────────────────


async def test_a_full_queue_drops_and_counts(app, written):
    app.state.usage = small = Ledger(app, Card(), size=3)
    for _ in range(5):
        small.add(row())
    assert small.dropped == 2 and len(await written(app)) == 3


async def test_a_call_is_the_same_when_its_row_cannot_be_kept(app, server, monkeypatch):
    async def down(*_a):
        raise psycopg.OperationalError("down")

    before = [w async for w in llm_adapter.stream_reply("hello")]
    monkeypatch.setattr(store, "add", down)
    assert [w async for w in llm_adapter.stream_reply("hello")] == before
    await app.state.usage.flush()
    assert (app.state.usage.dropped, app.state.usage.state) == (2, "degraded")
    monkeypatch.setattr(app.state.usage, "price", lambda **_: 1 / 0)
    assert [w async for w in llm_adapter.stream_reply("hello")] == before


async def test_measuring_takes_no_time(app):
    took = []
    for _ in range(1000):
        started = time.perf_counter()
        with Call(provider="ollama", model="gemma4:12b", own_machine=True, chars_in=100) as call:
            call.counted(10, 10)
        took.append((time.perf_counter() - started) * 1000)
    assert statistics.quantiles(took, n=100)[94] < 1.0


async def test_a_row_from_a_worker_thread_is_written_without_being_asked_for(running):
    app, _http = running
    await asyncio.to_thread(through()[1].complete, "s", "p")
    for _ in range(40):
        await asyncio.sleep(0.05)
        async with app.state.store.pool.connection() as conn:
            if (await (await conn.execute("SELECT count(*) FROM ai_usage")).fetchone())[0]:
                return
    raise AssertionError("the writer did not wake up")


async def test_a_row_is_never_changed(app, written):
    app.state.usage.add(row())
    await written(app)
    with pytest.raises(psycopg.errors.RaiseException):
        async with app.state.store.pool.connection() as conn:
            await conn.execute("UPDATE ai_usage SET tokens_in = 0")


# ── limits ───────────────────────────────────────────────────────────────────


async def limit(http, **wanted) -> dict:
    res = await http.put("/v1/usage/limits", json={"limits": [{"period": "day", "measure": "tokens", "amount": 50, "onReach": "stop", **wanted}]})
    assert res.status_code == 200, res.text
    return res.json()["limits"][0]


async def test_a_limit_stops_an_outside_model_and_never_the_owners_own(running, written):
    app, http = running
    outside, asked = through(**OUTSIDE)
    own, local = through()
    await asyncio.to_thread(asked.complete, "s" * 100, "p" * 100)               # no limit is set: it goes
    assert (await limit(http))["state"] == "over"
    with pytest.raises(meter.LimitReached) as refused:
        await asyncio.to_thread(asked.complete, "s", "p")
    assert str(refused.value) == meter.LIMIT_LINE
    await asyncio.to_thread(local.complete, "s", "p")
    assert (outside.asked, own.asked) == (1, 1)
    held = [r for r in await written(app) if r.status == "refused"]
    assert [(r.tokens_in, r.cost_micros, r.error_code) for r in held] == [(0, 0, "limit")]
    totals = (await http.get("/v1/usage")).json()["totals"]
    assert (totals["calls"], totals["refused"]) == (2, 1)
    assert (await http.put("/v1/usage/limits", json={"limits": []})).status_code == 200
    await asyncio.to_thread(asked.complete, "s", "p")
    assert outside.asked == 2


async def test_a_limit_that_warns_stops_nothing_and_one_for_a_feature_only_that(running):
    app, http = running
    outside, asked = through(**OUTSIDE)
    app.state.usage.add(row(tokens_in=1000, feature="ask"))
    await limit(http, onReach="warn")
    await asyncio.to_thread(asked.complete, "s", "p")
    await limit(http, feature="ask")
    await asyncio.to_thread(asked.complete, "s", "p")
    with pytest.raises(meter.LimitReached), doing("ask"):
        await asyncio.to_thread(asked.complete, "s", "p")
    assert outside.asked == 2


async def test_the_person_hears_the_honest_line(running, server, monkeypatch):
    app, http = running
    monkeypatch.setattr(llm_adapter, "_host", "https://models.example.com")
    app.state.usage.add(row(tokens_in=1000))
    await limit(http)
    answer = await say(http, "how are you")
    assert " ".join(s["text"] for s in answer["sentences"]) == meter.LIMIT_LINE and server.asked == 0


async def test_a_question_that_a_limit_holds_back_says_so(running):
    app, http = running
    inner, app.state.providers["llm_provider"] = through(**OUTSIDE)
    meeting = await seed_scribe(app.state.store.pool, WORDS)
    app.state.usage.add(row(tokens_in=1000))
    await limit(http)
    _, events = await ask(http, {}, {"meetingId": meeting}, "When?")
    assert dict(events)["error"] == {"error": "limit_reached", "detail": meter.LIMIT_LINE} and inner.asked == 0


async def test_a_limit_in_money_counts_money(running, written, tmp_path):
    app, http = running
    file = tmp_path / "rates.json"
    file.write_text(json.dumps({"version": "2027-01", "currency": "CAD", "rates": [
        {"provider": "ollama", "model": "big:cloud", "from": "2020-01-01", "in": 1, "out": 1}]}))
    from app.local.usage import rates

    app.state.usage.card = rates.read(str(file))
    inner, asked = through(**OUTSIDE)
    app.state.usage.add(row(tokens_in=10**6))                   # the owner's own: it costs nothing
    assert (await limit(http, measure="money", amount=40))["state"] == "ok"
    await asyncio.to_thread(asked.complete, "s" * 80, "p" * 80)
    [paid] = [r for r in await written(app) if not r.own_machine]
    assert (paid.cost_micros, paid.currency, paid.rate_version) == (paid.tokens_in + paid.tokens_out, "CAD", "2027-01")
    with pytest.raises(meter.LimitReached):
        await asyncio.to_thread(asked.complete, "s", "p")
    assert inner.asked == 1


async def test_what_was_stopped_stays_stopped_when_the_limits_cannot_be_read(running, monkeypatch):
    app, http = running
    inner, asked = through(**OUTSIDE)
    app.state.usage.add(row(tokens_in=1000))
    await limit(http)
    with pytest.raises(meter.LimitReached):
        await asyncio.to_thread(asked.complete, "s", "p")

    async def down(*_a, **_k):
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(store, "limits", down)
    with pytest.raises(meter.LimitReached):
        await asyncio.to_thread(asked.complete, "s", "p")
    with doing("ask"):                                          # never asked about before: nobody is held up
        await asyncio.to_thread(asked.complete, "s", "p")
    assert inner.asked == 1


async def test_asking_on_the_event_loop_does_not_hang(running):
    app, http = running
    app.state.usage.add(row(tokens_in=1000))
    await limit(http)
    started = time.monotonic()
    assert through(**OUTSIDE)[1].complete("s", "p").strip() == "Fine."          # it cannot wait there, and does not
    assert time.monotonic() - started < 1


# ── whose rows ───────────────────────────────────────────────────────────────


async def test_two_people_never_see_each_other(tenant_engine):
    http, app, as_user = tenant_engine
    ann, bob = as_user("usage-ann"), as_user("usage-bob")
    with tenancy.tenant_scope(tenancy.tenant_key("usage-ann")):
        await asyncio.to_thread(through()[1].complete, "s" * 400, "p")
    await app.state.usage.flush()
    assert (await http.put("/v1/usage/limits", headers=ann, json={"limits": [
        {"period": "day", "measure": "tokens", "amount": 10}]})).status_code == 200
    mine, theirs = [(await http.get("/v1/usage", headers=who)).json() for who in (ann, bob)]
    assert (mine["totals"]["calls"], theirs["totals"]["calls"]) == (1, 0)
    assert (len(mine["limits"]), len(theirs["limits"])) == (1, 0)
    assert (await http.get("/v1/usage/calls", headers=bob)).json()["calls"] == []
    assert len((await http.get("/v1/usage/export", headers=bob)).text.splitlines()) == 1
    for path in ("", "/calls", "/limits", "/export"):
        assert (await http.get(f"/v1/usage{path}")).status_code == 401


async def test_erase_takes_everything_and_a_call_under_way_leaves_nothing(running, written):
    app, http = running
    go = threading.Event()

    class Slow(Pretend):
        def stream(self, *args, **kw):
            go.wait(20)
            yield from super().stream(*args, **kw)

    llm = meter.metered({"llm": Slow()})["llm"]
    app.state.usage.add(row())
    await app.state.usage.flush()
    app.state.usage.add(row())                                  # still in the queue
    await limit(http)
    under_way = asyncio.create_task(asyncio.to_thread(llm.complete, "s", "p"))
    await asyncio.sleep(0.1)
    assert (await http.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    go.set()
    await under_way
    assert await written(app) == [] and (await http.get("/v1/usage/limits")).json()["limits"] == []
    await asyncio.to_thread(through()[1].complete, "s", "p")
    assert len(await written(app)) == 1                         # and the next one is kept again


@pytest.mark.parametrize("mode", ["senior_care", "classroom"])
async def test_restricted_products_keep_nothing_and_take_no_limit(throwaway_schema, monkeypatch, mode):
    from tests.voice.unit.tool_fakes import load_profile

    monkeypatch.setattr("app.local.app.load_profile", lambda _path: load_profile(mode))
    app = await make_app(throwaway_schema)
    try:
        assert isinstance(ledger(app), NoLedger)
        await asyncio.to_thread(through()[1].complete, "s", "p")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            seen = (await http.get("/v1/usage")).json()
            assert (seen["state"], seen["totals"]["calls"]) == ("off", 0)
            put = await http.put("/v1/usage/limits", json={"limits": []})
            assert (put.status_code, put.json()["error"]) == (403, "mode_not_allowed")
    finally:
        await app.state.store.close()


# ── age ──────────────────────────────────────────────────────────────────────


async def test_an_old_day_is_summed_up_before_its_calls_go(app, written):
    now = datetime.now(UTC)
    for age, tokens in ((100, 7), (100, 5), (95, 3), (2, 1)):
        app.state.usage.add(row(at=now - timedelta(days=age), tokens_in=tokens))
    await app.state.usage.flush()
    for _ in range(2):                                          # a second round changes nothing
        await retention.run_sweep_once(app.state.store.pool, 0, 0, usage_days=90, usage_sums_days=1000)
    assert [r.tokens_in for r in await written(app)] == [1]
    async with app.state.store.pool.connection() as conn:
        sums = await (await conn.execute("SELECT calls, tokens_in FROM ai_usage_days ORDER BY day")).fetchall()
    assert sums == [(2, 12), (1, 3)]
    await retention.run_sweep_once(app.state.store.pool, 0, 0, usage_days=90, usage_sums_days=98)
    async with app.state.store.pool.connection() as conn:
        assert (await (await conn.execute("SELECT sum(calls) FROM ai_usage_days")).fetchone())[0] == 1


@pytest.mark.parametrize(("name", "value"), [("VOXSCRIBE_USAGE_RETENTION_DAYS", "30"), ("VOXSCRIBE_USAGE_SUMS_RETENTION_DAYS", "0")])
def test_an_age_limit_that_loses_the_figures_stops_the_start(monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        Config.from_env(env_file="/nonexistent")
    assert name in capsys.readouterr().err


async def test_a_rate_card_that_cannot_be_read_stops_the_start(throwaway_schema, tmp_path):
    from tests.conftest import _DB_URL

    settings = Config(database_url=_DB_URL, data_dir=str(tmp_path), providers="fake", usage_rates_file=str(tmp_path / "none.json"))
    with pytest.raises(RuntimeError, match="VOXSCRIBE_USAGE_RATES_FILE"):
        await make_app(throwaway_schema, settings=settings)
