"""The page "What Vox knows about you", what Vox proposes to keep, and what an answer used. Invented people and words."""
from __future__ import annotations

from tests.ask.conftest import keys as keys
from tests.ask.conftest import running as running
from tests.projects.conftest import note, project


async def test_what_a_project_remembers_is_not_on_the_page_nor_in_its_file(running):
    app, http = running
    key = await project(http, "Lantern walk")
    await note(app, key, "The zebra boat sails on 3 March")
    assert (await http.post("/v1/memory", json={"content": "Remember that my sister Maya paints"})).status_code == 201
    page, text = await http.get("/v1/memory/known"), await http.get("/v1/memory/known/text")
    assert [(g["id"], [i["content"] for i in g["items"]]) for g in page.json()["groups"]] == [("people", ["My sister Maya paints"])]
    assert page.json()["projects"] == [{"id": key, "name": "Lantern walk", "items": 1}]
    assert "zebra" not in page.text + text.text and "My sister Maya paints (you wrote it" in text.text
