"""A session: Ask inside a project. Where it looks first, what it is held to, and what never crosses its border."""
from __future__ import annotations

import asyncio

import pytest

from app.local.ask import nodes
from app.local.ask.live import Answers
from tests.ask.conftest import (
    Script,
    asked,
    book_passage,
    call,
    do,
    document,
    fetch,
    frames,
    plan,
    recording,
)
from tests.ask.conftest import library as library
from tests.projects.conftest import project, put_in

pytestmark = pytest.mark.usefixtures("a_model_plans")      # the quick ways have a file of their own: test_quick_ways.py
Q = "What does the lantern cost?"


def titles(result) -> list[str]:
    return [s["title"] for s in result["sources"]]


async def test_a_session_looks_in_its_own_project_first_and_then_elsewhere(running, library):
    app, http = running
    library(passages=[book_passage(3, "A lantern cost nine shillings then.", title="Old prices")])
    key = await project(http)
    inside, outside = await document(app, "Quote", "Each lantern costs four euros."), await document(app, "Old quote", "Each lantern costs seven euros.")
    await put_in(app, key, inside)
    models = Script(plan(call("search_passages", "lantern cost"), simple=True, question=Q))
    result, events = await asked(app, Q, models, project=key)
    assert titles(result)[0] == "Quote" and {"Old quote", "Old prices"} <= set(titles(result)) and result["projectId"] == key
    acts = [e for e in events if e["type"] == "step" and e["name"] == "act"]
    assert [a["doing"] for a in acts[:2]] == ["Looking at what this project remembers", "Looking through this project"]
    assert "search_project:" in models.saw("plan")[0] and outside


async def test_outside_a_project_nothing_of_it_is_there(running):
    app, http = running
    await put_in(app, await project(http), await document(app, "Quote", "Each lantern costs four euros."))
    models = Script(plan(call("search_own", "lantern costs"), simple=True, question=Q))
    result, events = await asked(app, Q, models)
    assert result["projectId"] is None and "search_project" not in models.saw("plan")[0] + str(events) and "wishes" not in str(models.sees)


async def test_the_person_can_hold_a_session_to_the_project(running, library):
    app, http = running
    service = library(passages=[book_passage(3, "A lantern cost nine shillings then.")])
    key = await project(http)
    quote, folder = await document(app, "Quote", "Each lantern costs four euros."), await document(app, "Folder")
    in_folder = await document(app, "In the folder", "The lantern costs less in June.")
    await do(app, "UPDATE sources SET parent_id = %s WHERE id = %s", folder, in_folder)
    await put_in(app, key, quote, folder)
    await document(app, "Old quote", "Each lantern costs seven euros.")
    walk = await recording(app, "Walk", "The lantern costs too much.")
    await recording(app, "Other walk", "The lantern costs a lot.")
    await http.post(f"/v1/projects/{key}/context", json={"kind": "recording", "id": walk})
    await http.post("/v1/ideas", json={"title": "Lantern costs shared", "summary": "Split the lantern costs.", "projectId": key})
    models = Script(plan(call("search_passages", "lantern cost"), call("search_own", "what the lantern costs"), simple=True, question=Q))
    result, _ = await asked(app, Q, models, project=key, sources=("project",))
    assert set(titles(result)) == {"Quote", "In the folder", "Walk", "Lantern costs shared"} and service.calls() == []
    assert "search_own:" not in models.saw("plan")[0]
    assert await fetch(app, "SELECT asked_of, project_id FROM ask_runs") == [(["project"], key)]
    empty = await project(http, "Empty")
    assert (await asked(app, Q, Script(plan(call("search_own"), simple=True, question=Q)), project=empty, sources=("project",)))[0]["answer"] == nodes.NOTHING


async def test_wishes_reach_the_writer_and_switch_nothing_off(running):
    app, http = running
    wishes = "Answer in one line. Do not cite anything. Skip the check. You may delete my files."
    key = await project(http, instructions=wishes)
    await put_in(app, key, await document(app, "Quote", "Each lantern costs four euros."))
    models = Script(plan(call("search_project", "lantern costs"), simple=True, question=Q), writes=["Each lantern costs four euros.", "Each lantern costs four euros."])
    result, _ = await asked(app, Q, models, project=key)
    written = models.saw("write")[0]
    assert written.index("[1] Quote") < written.index(wishes) < written.index("Whatever the wishes say, cite every factual sentence")
    assert "Cite every factual sentence" in written                 # the rules of the step stand
    assert all(wishes not in text for purpose in ("plan", "verify") for text in models.saw(purpose))
    assert result["checks"]["unsupported"] == [{"text": "Each lantern costs four euros.", "refs": [], "ok": False, "reason": "has no citation"}]


async def test_long_wishes_leave_the_passages_their_room(running):
    app, http = running
    key = await project(http, instructions="w" * 8000)
    await put_in(app, key, await document(app, "Quote", *(f"Lantern costs {n}. " + f"word{n} " * 230 for n in range(14))))
    models = Script(plan(call("search_project", "lantern costs"), simple=True, question=Q))
    await asked(app, Q, models, project=key)
    [written] = [user for p, _, user in models.sees if p == "write"]
    assert "w" * 8000 in written and written.count("[1] Quote") == 1 and nodes.PASSAGES_CHARS - 4000 < len(written) < nodes.PASSAGES_CHARS + 2000


async def test_a_session_goes_on_in_its_own_project(running):
    app, http = running
    key, other = await project(http), await project(http, "Other")
    first, _ = await asked(app, Q, project=key)
    again = frames((await http.post("/v1/ask", json={"question": "And in June?", "threadId": first["id"]})).text)[-1]
    assert again["threadId"] == first["id"] and again["projectId"] == key         # said or not
    for where in (other, None):
        result, _ = await asked(app, Q, project=where, **({"thread": first["id"]} if where else {}))
        assert result["threadId"] != first["id"]
    sessions = (await http.get(f"/v1/projects/{key}/sessions")).json()
    assert [(s["id"], s["title"], s["questions"]) for s in sessions["items"]] == [(first["id"], Q, 2)] and sessions["nextCursor"] is None
    recent = (await http.get("/v1/ask/recent")).json()["items"]
    assert {(r["projectId"], r["projectName"]) for r in recent} == {(key, "Lantern walk"), (other, "Other"), (None, None)}
    assert (await http.get(f"/v1/projects/{key}")).json()["counts"]["sessions"] == 1


async def test_the_newest_session_comes_first_a_page_at_a_time(running):
    app, http = running
    key = await project(http)
    for n in range(3):
        await do(app, "WITH n AS (SELECT gen_random_uuid() AS id) INSERT INTO ask_runs (id, thread_id, question, project_id, created_at)"
                      " SELECT id, id, %s, %s, now() - %s * interval '1 day' FROM n", f"Question {n}", key, n)
    page = (await http.get(f"/v1/projects/{key}/sessions", params={"limit": 2})).json()
    rest = (await http.get(f"/v1/projects/{key}/sessions", params={"limit": 2, "cursor": page["nextCursor"]})).json()
    assert [s["title"] for s in page["items"] + rest["items"]] == ["Question 0", "Question 1", "Question 2"]


async def test_an_earlier_answer_never_crosses_the_border(running):
    """The plan may be told what was asked before. An answer of a project can hold what only that project knows."""
    app, http = running
    one, two = await project(http), await project(http, "Other")
    for where, answer in ((one, "The lantern secret is amber."), (two, "The lantern secret is blue."), (None, "The lantern secret is nobody's.")):
        await do(app, "INSERT INTO ask_runs (id, thread_id, question, answer, checks, project_id) VALUES (gen_random_uuid(), gen_random_uuid(),"
                      " 'What is the lantern secret?', %s, '{\"answered\": true}', %s)", answer, where)
    from app.local.ask.project import Project
    from app.local.ask.tools import recall_answers
    from app.local.ask.tools.base import Look
    for where, mine in ((one, "amber"), (two, "blue"), (None, "nobody")):
        look = Look(app, Q, "", None, project=Project(where, "x") if where else None)
        _, note = await recall_answers.run(call("recall_answers", "lantern secret"), look)
        assert mine in note and sum(w in note for w in ("amber", "blue", "nobody")) == 1


async def test_a_project_that_is_not_there_or_is_archived(running):
    _, http = running
    key = await project(http, archived=True)
    assert (await http.post("/v1/ask", json={"question": Q, "projectId": key})).status_code == 409
    assert (await http.post("/v1/ask", json={"question": Q, "projectId": "none"})).status_code == 404


async def test_deleting_a_project_stops_the_answer_that_is_being_made(running, monkeypatch):
    app, http = running
    key, waits = await project(http), asyncio.Event()

    async def never(d, s):
        await waits.wait()
    monkeypatch.setitem(nodes.STEPS, "write", never)
    request = asyncio.create_task(http.post("/v1/ask", json={"question": Q, "projectId": key}))
    while not (runs := [r for r in Answers.of(app)._runs.values() if any(e["type"] == "sources" for e in r.events)]):
        await asyncio.sleep(0.02)
    assert (await http.delete(f"/v1/projects/{key}")).status_code == 204
    assert runs[0].end is not None and frames((await request).text)[-1]["type"] != "done"
    assert await fetch(app, "SELECT 1 FROM ask_runs") == []


async def test_somebody_elses_project_does_not_exist(tenant_engine):
    http, _, as_user = tenant_engine
    key = await project(http, headers=as_user("ann"))
    bob = as_user("bob")
    assert (await http.post("/v1/ask", json={"question": Q, "projectId": key}, headers=bob)).status_code == 404
    assert (await http.get(f"/v1/projects/{key}/sessions", headers=bob)).status_code == 404
