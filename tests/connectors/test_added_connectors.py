"""MCP servers the person adds (VOX-TLS-027), against a pretend one on this machine. Nothing leaves it."""
from __future__ import annotations

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("mcp")

from app.local.connectors import added  # noqa: E402
from app.local.tool_graphs import added as graph  # noqa: E402
from tests.connectors import library_service  # noqa: E402
from tests.connectors.library_service import INJECTION, TOKEN, LibraryService  # noqa: E402
from tests.test_client_turns import engine, model, rows, said, say  # noqa: E402, F401 - fixture
from tests.test_connector_secrets import FakeKeys  # noqa: E402
from tests.test_tenancy import keys, tenant_engine  # noqa: E402, F401 - fixtures

FIND = "bookhound_find_documents"


@pytest.fixture
def service(monkeypatch):
    first = library_service.DEFINITIONS[0]
    monkeypatch.setattr(library_service, "DEFINITIONS", [
        {**first, "annotations": {"readOnlyHint": True}}, *library_service.DEFINITIONS[1:]])
    with LibraryService() as running_service:
        yield running_service


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as (app, http):
        app.state.secret_keys = FakeKeys()
        assert (await http.put("/v1/settings", json={"privacyMode": "connectors"})).status_code == 200
        yield app, http


async def add(http, service, **more) -> dict:
    r = await http.post("/v1/added-connectors", json={"title": "Old Books", "address": service.url, "token": TOKEN, "enabled": [FIND], **more})
    assert r.status_code == 201, r.text
    return r.json()


# ── adding ───────────────────────────────────────────────────────────────────


async def test_a_server_is_looked_at_first_and_nothing_is_stored(running, service):
    app, http = running
    found = (await http.post("/v1/added-connectors/look", json={"address": service.url, "token": TOKEN})).json()["tools"]
    assert [t["name"] for t in found][0] == FIND and len(found) == 4
    assert (found[0]["readsOnly"], found[1]["readsOnly"], found[0]["enabled"]) == (True, False, False)
    assert found[0]["schema"]["required"] == ["query"]
    assert (await http.get("/v1/added-connectors")).json() == {"connectors": []}
    assert await rows(app, "SELECT 1 FROM connector_secrets") == []


async def test_it_is_added_with_the_tools_that_were_ticked_and_its_key_is_never_shown(running, service, caplog):
    app, http = running
    with caplog.at_level("DEBUG"):
        made = await add(http, service)
        ran = (await http.post(f"/v1/added-connectors/{made['id']}/run", json={"tool": FIND, "arguments": {"query": "lighthouse"}})).json()
    assert [t["name"] for t in made["tools"] if t["enabled"]] == [FIND]
    assert ran["ok"] and "Lighthouse Keeping" in ran["text"]
    stored = str(await rows(app, "SELECT row_to_json(c)::text FROM added_connectors c")) + str(await rows(app, "SELECT row_to_json(t)::text FROM tool_calls t"))
    for text in (stored, caplog.text, str(made), str((await http.get("/v1/added-connectors")).json())):
        assert TOKEN not in text
    assert "lighthouse" not in stored and "lighthouse" not in caplog.text
    (_method, _what, headers) = service.requests[-1]
    assert headers["authorization"] == f"Bearer {TOKEN}"
    (page,) = [t for t in (await http.get("/v1/tools")).json()["tools"] if t["group"] == "added"]
    assert (page["name"], page["state"], page["kind"], page["id"]) == ("Old Books", "ready", "mcp", f"added-{made['id']}")
    detail = (await http.get(f"/v1/tools/{page['id']}")).json()
    assert detail["connection"]["address"].startswith("127.0.0.1:") and detail["lately"]["calls"] == 1


@pytest.mark.parametrize(("body", "status", "words"), [
    ({"address": "ftp://x.example/mcp"}, 400, "not an address"), ({"address": "https://me:pw@x.example/mcp"}, 400, "not an address"),
    ({"address": "https://x.example/mcp?key=1"}, 400, "not an address"), ({"address": "http://192.0.2.7/mcp"}, 400, "https://"),
    ({"address": "https://127.0.0.1/mcp"}, 400, "private network"), ({"address": "https://10.0.0.8/mcp"}, 400, "private network"),
    ({"address": "https://169.254.169.254/mcp"}, 400, "private network"), ({"address": "https://[::1]/mcp"}, 400, "private network")])
async def test_where_a_server_may_not_be(running, body, status, words):
    _app, http = running
    for path in ("/look", ""):
        r = await http.post(f"/v1/added-connectors{path}", json={"title": "X", **body})
        assert r.status_code == status and words in r.json()["detail"], r.text


async def test_a_wrong_key_and_a_server_that_misbehaves_are_told_plainly(running, service):
    _app, http = running
    look = "/v1/added-connectors/look"
    r = await http.post(look, json={"address": service.url, "token": "wrong"})
    assert r.status_code == 409 and "key" in r.json()["detail"] and INJECTION not in r.text
    for behaviour in ("redirect", "500", "404"):
        service.behaviour = behaviour
        r = await http.post(look, json={"address": service.url, "token": TOKEN})
        assert r.status_code == 409 and INJECTION not in r.text


async def test_one_is_added_once_and_removed_with_its_key(running, service):
    app, http = running
    made = await add(http, service)
    assert (await http.post("/v1/added-connectors", json={"title": "Again", "address": service.url, "token": TOKEN})).status_code == 409
    assert len(await rows(app, "SELECT 1 FROM connector_secrets")) == 1
    assert (await http.delete(f"/v1/added-connectors/{made['id']}")).status_code == 204
    assert await rows(app, "SELECT 1 FROM connector_secrets") == [] == await rows(app, "SELECT 1 FROM added_connectors")
    assert (await http.delete(f"/v1/added-connectors/{made['id']}")).status_code == 404


# ── using ────────────────────────────────────────────────────────────────────


async def test_a_tool_that_changed_is_not_called_until_the_person_looks_again(running, service):
    _app, http = running
    made = await add(http, service)
    service.behaviour = "changed"
    before = len(service.calls())
    run = {"tool": FIND, "arguments": {"query": "lighthouse"}}
    ran = (await http.post(f"/v1/added-connectors/{made['id']}/run", json=run)).json()
    assert (ran["ok"], ran["reasonCode"]) == (False, "tool_changed") and len(service.calls()) == before
    (row,) = [t for t in (await http.get("/v1/tools")).json()["tools"] if t["group"] == "added"]
    assert (row["state"], row["reasonCode"]) == ("degraded", "tool_changed")
    assert (await http.patch(f"/v1/added-connectors/{made['id']}", json={"enabled": [FIND]})).status_code == 200
    assert (await http.post(f"/v1/added-connectors/{made['id']}/run", json=run)).json()["ok"]


async def test_the_assistant_asks_it_by_name_and_what_comes_back_is_data(running, model, service):  # noqa: F811
    _app, http = running
    await add(http, service)
    model.reply = ["There is one about lighthouses."]
    answer = await say(http, "Ask Old Books about lighthouse keeping")
    assert (answer["route"], said(answer)) == ("added_connector", "Asking Old Books. There is one about lighthouses. That's from Old Books.")
    assert "<<<UNTRUSTED added.call>>>" in str(model.asked[-1])
    service.answer = {"documents": [{"title": "Lamp " * 3_000}]}
    await say(http, "Ask Old Books about lamps")
    assert str(model.asked[-1]).count("Lamp ") < 1_000                 # the reply model gets the beginning, not a book
    model.reply = ["Sure."]
    assert (await say(http, "Ask Older Books about lighthouse keeping"))["route"] != "added_connector"


async def test_the_assistant_uses_only_what_was_ticked_and_only_reads(running, model, service):  # noqa: F811
    _app, http = running
    made = await add(http, service, enabled=["bookhound_search_passages"])          # ticked, but it does not say that it only reads
    before = len(service.calls())
    assert said(await say(http, "ask Old Books about lighthouses")) == "Asking Old Books. " + graph.ONLY_ON_ITS_PAGE.format(title="Old Books")
    assert len(service.calls()) == before
    assert (await http.post(f"/v1/added-connectors/{made['id']}/run", json={"tool": FIND, "arguments": {"query": "lamp"}})).json()["ok"]


async def test_offline_nothing_is_visited(running, service):
    _app, http = running
    made = await add(http, service)
    assert (await http.put("/v1/settings", json={"privacyMode": "offline"})).status_code == 200
    before = len(service.requests)
    assert not (await http.post(f"/v1/added-connectors/{made['id']}/run", json={"tool": FIND, "arguments": {"query": "x"}})).json()["ok"]
    assert (await http.post("/v1/added-connectors/look", json={"address": "https://mcp.example.com/mcp"})).status_code == 409
    assert len(service.requests) == before


async def test_one_person_never_sees_anothers(tenant_engine, service):  # noqa: F811
    http, app, as_user = tenant_engine
    app.state.secret_keys = FakeKeys()
    ann, bob = as_user("added-ann"), as_user("added-bob")
    for who in (ann, bob):
        await http.put("/v1/settings", json={"privacyMode": "connectors"}, headers=who)
    r = await http.post("/v1/added-connectors", json={"title": "Old Books", "address": service.url, "token": TOKEN}, headers=ann)
    assert r.status_code == 201
    assert (await http.get("/v1/added-connectors", headers=bob)).json() == {"connectors": []}
    assert (await http.post(f"/v1/added-connectors/{r.json()['id']}/run", json={"tool": FIND}, headers=bob)).status_code == 404


# ── rules without a server ───────────────────────────────────────────────────


def connector(title, *tools) -> added.Added:
    from datetime import UTC, datetime

    now = datetime(2026, 12, 28, tzinfo=UTC)
    return added.Added("1", title, "https://x.example/mcp", tools, None, now, now)


@pytest.mark.parametrize(("text", "title", "words"), [
    ("Hey Vox, ask Rover about black holes", "Rover", "black holes"), ("search Garden Notes for blob storage?", "Garden Notes", "blob storage"),
    ("ask Rover what a quasar is", "Rover", "what a quasar is"), ("use rover to find a bakery", "Rover", "a bakery")])
def test_a_connector_is_called_by_its_name(text, title, words):
    found = graph.match(text, [connector("Rover"), connector("Garden Notes")])
    assert (found["connector"].title, found["words"]) == (title, words)


@pytest.mark.parametrize("text", ["ask Rovering what happened", "ask my sister about dinner", "tell me about Rover", "ask Rover", "use the car"])
def test_other_words_are_not(text):
    assert graph.match(text, [connector("Rover")]) is None


def test_a_tool_fits_only_when_it_needs_nothing_but_words():
    def tool(name, required, reads=True, enabled=True):
        return added.AddedTool(name, "d", "", {"properties": {k: {"type": "string"} for k in required}, "required": required}, reads, enabled)

    assert graph.fitting((tool("fetch", ["url"]), tool("search", ["query", "objective"])), "x") == (
        "search", {"query": "x", "objective": "Answer the person's question."})
    for unfit in (tool("ask", ["repo", "question"]), tool("search", ["query"], reads=False), tool("search", ["query"], enabled=False)):
        assert graph.fitting((unfit,), "x") is None
