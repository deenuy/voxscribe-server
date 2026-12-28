"""Ask over HTTP: an answer goes on without its page, two people, stop, a restart, erase and export. The first five are
Bookhound's tests of its live answers (tests/test_live.py, Apache License 2.0)."""
from __future__ import annotations

import asyncio
import io
import json
import tarfile

import pytest

from app.local.ask import graph, nodes
from app.local.ask import library as shelf
from app.local.ask.live import Answers
from tests.ask.conftest import Script, asked, book_passage, call, do, document, fetch, frames, plan
from tests.connectors.library_service import BELL, PASSAGES
from tests.test_client_turns import engine

TEXT = "Every boat must leave the harbour before the evening bell rings."
Q = "When must a boat leave the harbour?"


@pytest.fixture
def held(monkeypatch):
    """The write step waits until the test lets it go."""
    go, real = asyncio.Event(), nodes.STEPS["write"]

    async def write(d, s):
        await go.wait()
        return await real(d, s)
    monkeypatch.setitem(nodes.STEPS, "write", write)
    return go


async def started(app, http, text=Q, headers=None) -> tuple[str, asyncio.Task]:
    """(the run, the request that reads it). The client of these tests gives a stream only when it is over."""
    before = set(Answers.of(app)._runs)
    request = asyncio.create_task(http.post("/v1/ask", json={"question": text}, headers=headers or {}))
    for _ in range(1500):       # a busy machine takes its time to begin
        if new := [r for k, r in Answers.of(app)._runs.items() if k not in before and any(e["type"] == "sources" for e in r.events)]:
            return new[0].id, request
        await asyncio.sleep(0.02)
    raise AssertionError("it did not begin")


async def test_the_question_is_kept_before_the_answer(running, held):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    run, request = await started(app, http)
    assert await fetch(app, "SELECT question, answer FROM ask_runs WHERE id = %s", run) == [(Q, None)]
    held.set()
    events = frames((await request).text)
    assert events[-1]["answer"] and await fetch(app, "SELECT answer FROM ask_runs WHERE id = %s", run) == [(events[-1]["answer"],)]


async def test_a_page_that_is_left_or_reloaded_reads_along_from_the_start(running, held):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    run, request = await started(app, http)
    request.cancel()                    # the page is closed here
    along = asyncio.create_task(http.get(f"/v1/ask/runs/{run}/live"))
    held.set()
    again = frames((await along).text)
    assert again[0]["type"] == "started" and again[0]["ms"] >= 0 and again[-1]["type"] == "done" and again[-1]["id"] == run
    assert frames((await http.get(f"/v1/ask/runs/{run}/live")).text)[1:] == again[1:]        # just ended, and still there


async def test_it_can_be_stopped(running, held):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    run, request = await started(app, http)
    assert (await http.post(f"/v1/ask/runs/{run}/stop")).json() == {"ok": True}
    assert frames((await request).text)[-1]["type"] != "done"
    assert (await http.post(f"/v1/ask/runs/{run}/stop")).json() == {"ok": False}
    [kept] = (await http.get(f"/v1/ask/threads/{run}")).json()["runs"]
    assert kept["answer"] is None and kept["question"] == Q


async def test_a_failure_is_told_to_a_page_that_comes_back_without_its_words(running, monkeypatch, caplog):
    _, http = running

    async def broken(*_a, **_k):
        raise RuntimeError("a secret prompt")
    monkeypatch.setattr(graph, "survey", broken)
    got = frames((await http.post("/v1/ask", json={"question": Q})).text)
    assert [e["type"] for e in got] == ["started", "doing", "error"] and "secret" not in str(got) + caplog.text
    assert frames((await http.get(f"/v1/ask/runs/{got[0]['id']}/live")).text)[-1] == got[-1]


async def test_an_answer_that_is_not_being_made_is_not_found(running):
    app, http = running
    result, _ = await asked(app, Q)
    assert (await http.get(f"/v1/ask/runs/{result['id']}/live")).status_code == 404


async def test_a_restart_in_the_middle_leaves_the_question(throwaway_schema, held):
    async with engine(throwaway_schema) as (app, http):
        await document(app, "Harbour rules", TEXT)
        run, request = await started(app, http)
        request.cancel()
    async with engine(throwaway_schema) as (app, http):
        [kept] = (await http.get(f"/v1/ask/threads/{run}")).json()["runs"]
        assert (kept["question"], kept["answer"]) == (Q, None)
        assert (await http.get(f"/v1/ask/runs/{run}/live")).status_code == 404
        held.set()
        events = frames((await http.post("/v1/ask", json={"question": Q, "threadId": run})).text)
        assert events[-1]["type"] == "done" and events[-1]["threadId"] == run


async def test_two_people_never_see_each_others(tenant_engine, held):
    http, app, as_user = tenant_engine
    ann, bob = as_user("ann"), as_user("bob")
    run, request = await started(app, http, headers=ann)
    assert (await http.get(f"/v1/ask/runs/{run}/live", headers=bob)).status_code == 404
    assert (await http.post(f"/v1/ask/runs/{run}/stop", headers=bob)).json() == {"ok": False}
    held.set()
    assert frames((await request).text)[-1]["type"] == "done"
    for path in (f"/v1/ask/threads/{run}", f"/v1/ask/runs/{run}/sources/1"):
        assert (await http.get(path, headers=bob)).status_code == 404
    assert (await http.get("/v1/ask/recent", headers=bob)).json() == {"items": []}
    assert len((await http.get("/v1/ask/recent", headers=ann)).json()["items"]) == 1
    await http.delete(f"/v1/ask/recent/ask/{run}", headers=bob)
    assert (await http.get(f"/v1/ask/threads/{run}", headers=ann)).status_code == 200
    # a conversation of somebody else is not gone on with
    other = frames((await http.post("/v1/ask", json={"question": Q, "threadId": run}, headers=bob)).text)[-1]
    assert other["threadId"] == other["id"] != run


async def test_a_citation_opens_the_page_with_the_passage_marked(running, library):
    app, http = running
    service = library()
    page = f"Page 17\n\nThe keeper had many tasks.\n{BELL}\nIt was heard two miles away."
    real = service._look_up
    service._look_up = lambda name, args: ({"document_id": 14, "title": "Lighthouse Keeping", "page_count": 200, "pages": [{"page": 17, "text": page, "text_truncated": False}]}
                                           if name == "bookhound_read_pages" else real(name, args))
    result, _ = await asked(app, "Who rang the bell?", Script(plan(call("search_passages", "bell"), simple=True), writes=["It was rung by hand [1]."]))
    assert BELL not in str(await fetch(app, "SELECT r::text FROM ask_runs r"))
    path = f"/v1/ask/runs/{result['id']}/sources/1"
    opened = (await http.get(path)).json()
    assert opened["page"] == PASSAGES[0]["page"] and opened["text"][opened["mark"]["start"]:opened["mark"]["end"]] == BELL and opened["problem"] is None
    await http.get(path)
    assert service.calls().count("bookhound_read_pages") == 1           # opened again, it costs nothing
    app.state.ask_seen = shelf.Seen()
    service.answer = "The daily allowance of book text for this connector is used up."
    refused = (await http.get(path)).json()
    assert refused["text"] == "" and "all the text it allows for one day" in refused["problem"]
    assert (await http.get(f"/v1/ask/runs/{result['id']}/sources/9")).status_code == 404


async def test_a_citation_of_ones_own_is_read_again_and_says_when_it_is_gone(running):
    app, http = running
    key = await document(app, "Harbour rules", TEXT)
    result, _ = await asked(app, Q)
    path = f"/v1/ask/runs/{result['id']}/sources/1"
    assert (await http.get(path)).json()["text"] == TEXT
    await do(app, "DELETE FROM sources WHERE id = %s", key)
    assert (await http.get(path)).json()["problem"] == "This is not there any more."


async def test_recent_questions_and_searches_are_pinned_and_removed_for_good(running):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    first, _ = await asked(app, Q)
    await asked(app, "And the bell?", thread=first["id"])
    second, _ = await asked(app, "What rings in the evening?")
    found = (await http.post("/v1/ask/search", json={"query": "evening bell"})).json()
    await http.post("/v1/ask/search", json={"query": "evening bell"})
    async def names():
        return [(i["kind"], i["text"]) for i in (await http.get("/v1/ask/recent")).json()["items"]]
    assert await names() == [("search", "evening bell"), ("ask", "What rings in the evening?"), ("ask", Q)]
    assert (await http.put(f"/v1/ask/recent/ask/{first['id']}", json={"pinned": True})).status_code == 204
    assert (await names())[0] == ("ask", Q)
    assert (await http.get(f"/v1/ask/searches/{found['id']}")).json() == {"query": "evening bell"}
    for kind, key in (("ask", first["id"]), ("search", found["id"]), ("search", found["id"])):
        assert (await http.delete(f"/v1/ask/recent/{kind}/{key}")).status_code == 204
    assert await names() == [("ask", "What rings in the evening?")]
    assert await fetch(app, "SELECT id::text FROM ask_runs") == [(second["id"],)]


async def test_a_thumb_with_its_reasons_and_taken_back(running):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    result, _ = await asked(app, Q)
    path = f"/v1/ask/runs/{result['id']}/feedback"
    assert (await http.put(path, json={"good": False, "reasons": ["too_long"], "comment": "Shorter please"})).status_code == 204
    assert await fetch(app, "SELECT good, reasons, comment FROM ask_runs") == [(False, ["too_long"], "Shorter please")]
    await http.put(path, json={"good": None, "reasons": ["too_long"], "comment": "x"})
    assert await fetch(app, "SELECT good, reasons, comment FROM ask_runs") == [(None, [], None)]
    assert (await http.put(path, json={"good": False, "reasons": ["rude"]})).status_code == 400


async def test_a_search_groups_what_it_finds_and_a_book_found_by_name_comes_first(running, library):
    app, http = running
    library()
    await document(app, "Bell manual", "Ring the bell by hand.", "Oil the bell every week.")
    found = (await http.post("/v1/ask/search", json={"query": "lighthouse bell"})).json()
    assert [(g["title"], len(g["hits"])) for g in found["groups"]] == [("Lighthouse Keeping", 1), ("Bell manual", 2)]
    assert found["groups"][0]["about"].startswith("Ada Harbour, 1999") and found["groups"][0]["hits"][0]["page"] == 17


async def test_the_first_page_names_what_is_there_and_invents_nothing(running, library):
    app, http = running
    first = (await http.get("/v1/ask")).json()
    books = next(s for s in first["sources"] if s["id"] == "book_library")
    assert first["questions"] == [] and books["configured"] is False and books["reason"] == "The Book library connector is not configured. You can set it up in Tools."
    assert [s["id"] for s in first["sources"] if s["own"]] == ["recordings", "documents", "ideas", "conversations"]
    assert not any(s["id"] in ("calculator", "timers", "morning_brief") for s in first["sources"])
    library()
    await document(app, "Harbour rules", TEXT)
    first = (await http.get("/v1/ask")).json()
    assert first["questions"] == ["What are the main points of Harbour rules?"]
    assert next(s for s in first["sources"] if s["id"] == "book_library")["state"] == "ready"


async def test_erase_stops_what_is_made_and_leaves_nothing_and_export_has_it_all(running, held):
    app, http = running
    await document(app, "Harbour rules", TEXT)
    held.set()
    done, _ = await asked(app, Q)
    await http.post("/v1/ask/search", json={"query": "bell"})
    archive = (await http.get("/v1/data/export", headers={"X-Confirm": "export"})).content
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        [row] = [json.loads(x) for x in tar.extractfile("tables/ask_runs.jsonl").read().splitlines()]
        assert row["question"] == Q and tar.extractfile("tables/ask_searches.jsonl").read()
    held.clear()
    run, request = await started(app, http, "And another boat in the harbour?")
    assert (await http.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    await request
    assert Answers.of(app).find(run) is None and Answers.of(app).find(done["id"]) is None and not shelf.seen(app)._kept
    for table in ("ask_runs", "ask_searches", "ask_library_reads"):
        assert await fetch(app, f"SELECT 1 FROM {table}") == []


@pytest.mark.parametrize("mode, status", [("personal", 200), ("ideascribe", 200), ("senior_care", 403), ("classroom", 403)])
async def test_only_two_products_have_it(running, monkeypatch, mode, status):
    from app.local.routers import ask as routes
    monkeypatch.setattr(routes, "product_mode", lambda _app: mode)
    assert (await running[1].get("/v1/ask/recent")).status_code == status


async def test_a_question_is_words(running):
    _, http = running
    for body in ({"question": " "}, {"question": "x" * 2001}, {"question": Q, "threadId": "no"}, {}):
        assert (await http.post("/v1/ask", json=body)).status_code == 400


async def test_books_are_not_read_for_a_page_nobody_asked_for(running, library):
    service = library(passages=[book_passage(1)])
    await running[1].get("/v1/ask")
    assert service.calls() == []
