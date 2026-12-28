"""The trace of a turn and of a run, on the real engine: which spans there are, that they agree with the engine's
own rows, and that no word of anyone is in them (VOX-OBS-001, 002, 009)."""
from __future__ import annotations

import json
from collections import Counter

import httpx
import pytest

from app.local import llm_adapter
from app.local.observability import latency, spans, store
from app.local.observability.tracer import NoTracer
from tests.test_client_turns import engine, model, rows, running, said, say  # noqa: F401 - fixtures

MARKER = "zebramarker"


async def traced(app, turn_id: str) -> list[spans.Span]:
    await app.state.tracer.flush()
    return await store.trace(app.state.store.pool, spans.trace_id(turn_id))


def kinds(found) -> Counter:
    return Counter(s.kind for s in found)


async def everything(app) -> str:
    await app.state.tracer.flush()
    return str(await rows(app, "SELECT * FROM trace_records"))


async def test_a_turn_the_model_answers(running, model):  # noqa: F811
    app, http = running
    model.reply = [f"One {MARKER}.", "Two."]
    answer = await say(http, f"tell me about {MARKER}")
    found = await traced(app, answer["turnId"])
    assert kinds(found) == {"turn": 1, "heard": 1, "route": 1, "gate": len(await rows(
        app, "SELECT 1 FROM gate_records WHERE event IN ('decision', 'cue')")), "first_sentence": 1}
    [turn] = [s for s in found if s.kind == "turn"]
    assert (turn.span_id, turn.status) == (spans.root_id(turn.trace_id), "complete")
    assert {"route": "llm", "mode": "personal", "ended": "complete", "session": answer["sessionId"],
            "policy_version": answer["policyVersion"]}.items() <= turn.attributes.items()
    assert all(s.parent_span_id == turn.span_id for s in found if s is not turn)
    [heard] = [s for s in found if s.kind == "heard"]
    assert heard.attributes["words"] == 4
    assert MARKER not in await everything(app)


async def test_a_turn_a_tool_answers_agrees_with_the_tools_own_row(running):  # noqa: F811
    app, http = running
    answer = await say(http, "what is 18 percent of 240")
    found = await traced(app, answer["turnId"])
    [tool] = [s for s in found if s.kind == "tool_call"]
    [(row, status)] = await rows(app, "SELECT id, status FROM tool_calls WHERE turn_id = %s", (answer["turnId"],))
    assert (tool.attributes["tool_row"], tool.attributes["tool"], tool.status) == (row, "calc.evaluate", status)
    assert [s.attributes["route"] for s in found if s.kind == "turn"] == ["calculator"]


@pytest.mark.parametrize(("text", "route"), [("slow down", "control.slower"), ("goodbye", "closing"),
                                             ("what time is it", "clock"), ("set a timer for ten minutes", "reminder")])
async def test_every_turn_has_one_trace(running, text, route):  # noqa: F811
    app, http = running
    answer = await say(http, text)
    [turn] = [s for s in await traced(app, answer["turnId"]) if s.kind == "turn"]
    assert turn.attributes["route"] == route


async def test_the_model_call_carries_its_name_version_and_tokens(running, monkeypatch):  # noqa: F811
    """The real adapter against a pretend model server."""
    app, http = running

    async def chat(request):
        lines = [{"message": {"content": "Hello "}}, {"message": {"content": "there."}},
                 {"done": True, "prompt_eval_count": 812, "eval_count": 5}]
        return httpx.Response(200, content="\n".join(map(json.dumps, lines)))

    real = httpx.AsyncClient
    monkeypatch.undo()
    monkeypatch.setattr(llm_adapter.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(chat), **kw))
    answer = await say(http, "how are you")
    [call] = [s for s in await traced(app, answer["turnId"]) if s.kind == "model_call"]
    assert call.status == "ok" and {"model": "llama3.2", "tokens_in": 812, "tokens_out": 5}.items() <= call.attributes.items()
    assert call.attributes["instructions_version"].startswith("natural-") and "first_token_ms" in call.attributes


async def test_a_turn_is_the_same_without_a_tracer_or_a_store_for_it(running, model, monkeypatch):  # noqa: F811
    app, http = running
    with_it = await say(http, "how are you")

    async def broken(*_a):
        raise RuntimeError("no store")

    monkeypatch.setattr(store, "add", broken)
    down = await say(http, "how are you")
    await app.state.tracer.flush()
    with monkeypatch.context() as patch:
        patch.setattr(app.state, "tracer", NoTracer())
        without = await say(http, "how are you")
        assert (await http.get("/v1/health")).json()["traces"]["state"] == "off"
    assert said(with_it) == said(down) == said(without) and with_it["route"] == down["route"] == without["route"]


async def test_health_says_when_traces_are_lost(running, monkeypatch):  # noqa: F811
    app, http = running

    async def broken(*_a):
        raise RuntimeError("no store")

    monkeypatch.setattr(store, "add", broken)
    await say(http, "what time is it")
    await app.state.tracer.flush()
    traces = (await http.get("/v1/health")).json()["traces"]
    assert traces["state"] == "degraded" and traces["dropped"] > 0


async def test_the_export_holds_the_traces(running):  # noqa: F811
    import io
    import tarfile

    app, http = running
    await say(http, "what time is it")
    await app.state.tracer.flush()
    archive = await http.get("/v1/data/export", headers={"X-Confirm": "export"})
    with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
        lines = tar.extractfile("tables/trace_records.jsonl").read().decode().splitlines()
    assert {json.loads(line)["kind"] for line in lines} >= {"turn", "heard", "route", "gate"}


async def test_the_latency_report_reads_the_same_records(running):  # noqa: F811
    app, http = running
    for text in ("what time is it", "how are you", "what is 2 plus 2"):
        await say(http, text)
    await app.state.tracer.flush()
    async with app.state.store.pool.connection() as conn:
        times = await latency.measure(conn, 10)
    assert {step: len(v) for step, v in times.items() if step.startswith("first sentence")} == {
        "first sentence, by a rule": 2, "first sentence, by the reply model": 1}
    lines, over = latency.report({**times, "local tool": [900.0]})
    assert "local tool" in over and any("OVER" in line for line in lines)


# ── a run ────────────────────────────────────────────────────────────────────


@pytest.fixture
async def eng(throwaway_schema, throwaway_data_dir):
    pytest.importorskip("langgraph")
    from tests.agents.run_fakes import engine as run_engine

    async with run_engine(throwaway_schema, throwaway_data_dir) as made:
        yield made


async def test_a_runs_trace_agrees_with_its_journal_and_its_rows(eng):
    from tests.agents.run_fakes import record

    eng.tools(record("mail.search", {"query": None}), results={"mail.search": f"the {MARKER} text"})
    await eng.passed("researcher")
    eng.model({"hand_to": "researcher", "task": f"look for {MARKER}"}, {"tool": "mail.search", "args": {"query": MARKER}},
              {"answer": f"It says {MARKER}."}, {"answer": "You have one."})
    run = await eng.ask(f"any mail about {MARKER}")
    assert run.state == "finished"
    found = await traced(eng.app, run.id)
    tools = await eng.rows("SELECT id FROM tool_calls WHERE task_id = %s", run.id)
    journal = await eng.kinds(run.id)
    assert kinds(found)["run"] == 1 and {s.run_id for s in found} == {run.id}
    assert [s.attributes["tool_row"] for s in found if s.kind == "tool_call"] == [i for (i,) in tools]
    for kind in ("tool_call", "model_call", "handoff"):
        assert kinds(found)[kind] == journal.count(kind), kind
    [whole] = [s for s in found if s.kind == "run"]
    assert whole.attributes["tool_calls"] == 1 and whole.attributes["origin"] == "typed"
    assert MARKER not in await everything(eng.app)


async def test_a_failed_and_a_cancelled_run_have_their_trace(eng):
    eng.model()                                 # no model answers
    failed = await eng.ask("plan my week")
    assert failed.state == "failed"
    store_ = eng.store
    waiting = await store_.create_run("later", origin_kind="typed")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=eng.app), base_url="http://test")
    assert (await http.post(f"/v1/runs/{waiting.id}/cancel")).status_code == 200
    for run, state in ((failed, "failed"), (waiting, "cancelled")):
        assert [s.status for s in await traced(eng.app, run.id) if s.kind == "run"] == [state]


# ── one shape for the whole platform ─────────────────────────────────────────


async def test_the_steps_of_a_tools_graph_and_its_server_are_in_the_turns_trace(running, monkeypatch):  # noqa: F811
    from tests.tool_graphs.test_weather_graph import Provider

    app, http = running
    assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
    Provider(monkeypatch)
    answer = await say(http, "what's the weather in London Ontario tomorrow")
    await app.state.tracer.flush()
    whole = (await http.get(f"/v1/traces/{answer['turnId']}")).json()
    assert (whole["kind"], whole["attributes"]["route"], whole["status"]) == ("turn", "weather", "complete")
    assert [s["name"] for s in whole["steps"] if s["kind"] == "step"] == ["understand", "do", "check", "do", "check", "say"]
    assert [s["status"] for s in whole["steps"] if s["kind"] == "tool_call"] == ["failed", "executed"]
    assert "London" not in await everything(app)


async def test_a_search_that_the_turn_asked_for_is_in_its_trace(running, model, monkeypatch):  # noqa: F811
    from app.local.tools import web_search

    async def search(_query):
        return f"1. {MARKER}: The tower is tall. (https://example.org/x)"

    monkeypatch.setattr(web_search, "search", search)
    app, http = running
    assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
    model.reply = ["It is tall."]
    answer = await say(http, f"look up the {MARKER} tower")
    found = await traced(app, answer["turnId"])
    assert {"understand", "do", "check", "write", "say"} <= {s.name for s in found if s.kind == "step"}
    assert MARKER not in await everything(app)


async def test_a_step_that_fails_says_so(app):
    from app.local.observability import trace as traces
    from app.local.tool_graphs import shape
    from app.local.tools.runtime import CallContext

    async def broken(_talk):
        raise RuntimeError(MARKER)

    async def on(_talk):
        return "do"

    graph = shape.Graph("t", (), None, None, {"understand": on, "do": broken, "ask": on, "check": on, "say": on}, "Sorry.")
    async with traces.job(app, "a_job"):
        await graph.run(shape.Talk(app, CallContext(None, None), "x"))
    await app.state.tracer.flush()
    [job] = await store.recent(app.state.store.pool, limit=5)
    assert (job.kind, job.name, job.status) == ("job", "a_job", "ok")
    assert [(s.name, s.status) for s in await store.trace(app.state.store.pool, job.trace_id) if s.kind == "step"] == [
        ("understand", "ok"), ("do", "failed")]


async def test_a_job_that_fails_raises_and_says_so(app):
    from app.local.observability import trace as traces

    with pytest.raises(ValueError):
        async with traces.job(app, "memory_upkeep"):
            raise ValueError(MARKER)
    assert traces.current() is None
    await app.state.tracer.flush()
    [job] = await store.recent(app.state.store.pool, limit=5, kind="job")
    assert job.status == "failed" and MARKER not in await everything(app)


async def test_the_newest_come_first_and_an_unknown_one_is_not_found(running):  # noqa: F811
    app, http = running
    for text in ("what time is it", "what is 2 plus 2"):
        await say(http, text)
    await app.state.tracer.flush()
    listed = (await http.get("/v1/traces?limit=2")).json()["traces"]
    assert [t["attributes"]["route"] for t in listed] == ["calculator", "clock"] and listed[0]["steps"] == []
    for of in ("0" * 32, "nonsense", "' OR 1=1"):
        assert (await http.get(f"/v1/traces/{of}")).status_code == 404
    status = (await http.get("/v1/traces/status")).json()
    assert status["stored"] > 4 and status["dropped"] == 0 and status["viewer"] == "not_configured"


async def test_steps_of_the_same_millisecond_keep_their_order(app):
    from app.local.observability import trace as traces

    async with traces.job(app, "a_job"):
        for n in range(200):
            traces.current().add("step", since_ms=traces.now_ms(), tries=n)
    await app.state.tracer.flush()
    [job] = await store.recent(app.state.store.pool, limit=1)
    steps = [s for s in await store.trace(app.state.store.pool, job.trace_id) if s.kind == "step"]
    assert [s.attributes["tries"] for s in steps] == list(range(200))
