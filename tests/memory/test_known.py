"""The page "What Vox knows about you", what Vox proposes to keep, and what an answer used. Invented people and words."""
from __future__ import annotations

import logging

from app.local.memory_store import recall, uses
from app.local.memory_store import records as r
from app.local.memory_store.store import MemoryStore
from app.local.projects import noticing
from app.local.projects.learning import Note
from tests.ask.conftest import do, fetch
from tests.ask.conftest import keys as keys
from tests.ask.conftest import running as running
from tests.projects.conftest import note, project
from tests.projects.test_learning import LATER, Reads


async def test_what_a_project_remembers_is_not_on_the_page_nor_in_its_file(running):
    app, http = running
    key = await project(http, "Lantern walk")
    await note(app, key, "The zebra boat sails on 3 March")
    assert (await http.post("/v1/memory", json={"content": "Remember that my sister Maya paints"})).status_code == 201
    page, text = await http.get("/v1/memory/known"), await http.get("/v1/memory/known/text")
    assert [(g["id"], [i["content"] for i in g["items"]]) for g in page.json()["groups"]] == [("people", ["My sister Maya paints"])]
    assert page.json()["projects"] == [{"id": key, "name": "Lantern walk", "items": 1}]
    assert "zebra" not in page.text + text.text and "My sister Maya paints (you wrote it" in text.text


async def _asked(app, question: str) -> None:
    await do(app, "INSERT INTO ask_runs (id, thread_id, question, answer, checks, created_at, finished_at) SELECT i, i, %s, 'x', '{\"answered\": true}', now(), now()"
                  " FROM (SELECT gen_random_uuid() AS i) one", question)


async def test_a_proposal_is_used_nowhere_before_the_yes_and_a_no_is_remembered(running, caplog):
    caplog.set_level(logging.DEBUG)
    app, http = running
    said = "I prefer zebra meetings"
    models = Reads(Note("preference", "meetings", "kind", f"{said}.", (1,)))
    assert (await http.put("/v1/memory/learning", json={"on": True})).json()["on"]
    await _asked(app, f"{said}. What is the tide?")
    assert await noticing.round_for_tenant(app, LATER, models) == 1

    async def used() -> bool:
        store, reader = MemoryStore.for_app(app), r.Reader("researcher")
        dialog = await recall.RecallDialog(app).handle("What do you remember about me?", session_id="s", turn_id=None, history=None, facts=None)
        found = (*(await store.recall(reader, said)).trusted, *await store.stated(await store.lexemes(said)), *await store.stated([], everything=True))
        return bool(found) or "zebra" in f"{await recall.for_reply(app, said)} {dialog}"

    [waits] = (await http.get("/v1/memory/known")).json()["waiting"]
    assert waits["asks"] == "You said you prefer zebra meetings. Keep it?" and not waits["confirmed"] and not await used()
    assert (await http.delete(f"/v1/memory/{waits['id']}")).status_code == 204
    await _asked(app, f"{said}. What is the time?")
    await noticing.round_for_tenant(app, LATER, models)
    assert (await http.get("/v1/memory/known")).json()["waiting"] == []
    await do(app, "DELETE FROM memory_declined")
    await _asked(app, f"{said}. What is the date?")
    await noticing.round_for_tenant(app, LATER, models)
    [waits] = (await http.get("/v1/memory/known")).json()["waiting"]
    assert (await http.post(f"/v1/memory/{waits['id']}/confirm")).status_code == 200 and await used()
    assert "zebra" not in caplog.text


async def test_the_switch_is_off_and_nothing_older_is_ever_read(running):
    app, http = running
    models = Reads(Note("preference", "meetings", "kind", "I prefer morning meetings.", (1,)))
    assert not (await http.get("/v1/memory/known")).json()["learning"]["on"]
    for on in (None, True, False, True):         # off at first, and what was asked while it was off again
        if on is not None:
            await http.put("/v1/memory/learning", json={"on": on})
        assert await noticing.round_for_tenant(app, LATER, models) == 0 and models.sees == []
        if not on:
            await _asked(app, "I prefer morning meetings. What is the tide?")


async def test_a_receipt_has_no_words_and_counts_only_what_can_be_shown(running, caplog):
    caplog.set_level(logging.DEBUG)
    app, http = running
    told = (await http.post("/v1/memory", json={"content": "I am allergic to zebrawood"})).json()["id"]
    [item] = await MemoryStore.for_app(app).stated([], everything=True)
    for turn, reply in (("t1", "Take oak, because zebrawood is not for you."), ("t2", "Oak is a good choice.")):
        uses.given(turn, [item], "Which wood shall I take?", recall.COMMON)
        await uses.write_down(app.state.store.pool, session_id="s", turn_id=turn, reply=reply, passed=True)
    answers = (await http.get("/v1/memory/uses", params={"sessionId": "s"})).json()["answers"]
    assert [(a["answerId"], [i["id"] for i in a["used"]]) for a in answers] == [("t1", [told])]
    assert "zebra" not in caplog.text and "zebra" not in str(await fetch(app, "SELECT row_to_json(u)::text FROM memory_uses u"))
