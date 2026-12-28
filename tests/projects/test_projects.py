"""Projects over HTTP: the list, what belongs to one, and what goes and stays when it is deleted."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.ask.conftest import do, document, fetch, recording
from tests.projects.conftest import project


async def names(http, **query) -> list[str]:
    return [p["name"] for p in (await http.get("/v1/projects", params=query)).json()["items"]]


async def test_the_list_is_searched_sorted_and_pinned(running):
    app, http = running
    first, second, third = [await project(http, n) for n in ("Beacon", "anchor 100%", "Causeway")]
    await do(app, "UPDATE projects SET created_at = now() - interval '3 days', updated_at = now() - interval '3 days' WHERE id = %s", first)
    await do(app, "UPDATE projects SET created_at = now() - interval '2 days', updated_at = now() - interval '2 days' WHERE id = %s", second)
    assert await names(http) == ["Causeway", "anchor 100%", "Beacon"]
    assert await names(http, sort="name") == ["anchor 100%", "Beacon", "Causeway"]
    await do(app, "INSERT INTO ask_runs (id, thread_id, question, project_id) VALUES (gen_random_uuid(), gen_random_uuid(), 'q', %s)", first)
    assert (await names(http))[0] == "Beacon" and (await names(http, sort="created"))[0] == "Causeway"
    assert (await http.patch(f"/v1/projects/{second}", json={"pinned": True})).json()["pinned"] is True
    assert await names(http) == ["anchor 100%", "Beacon", "Causeway"]                 # pinned first, and a pin is no activity
    assert await names(http, query="100%") == ["anchor 100%"] and await names(http, query="_") == []
    page = (await http.get("/v1/projects", params={"limit": 2})).json()
    rest = (await http.get("/v1/projects", params={"limit": 2, "cursor": page["nextCursor"]})).json()
    assert [p["name"] for p in page["items"] + rest["items"]] == ["anchor 100%", "Beacon", "Causeway"] and rest["nextCursor"] is None
    assert (await http.get("/v1/projects", params={"cursor": "x"})).status_code == 400
    assert third


async def test_an_archived_project_is_out_of_the_list_and_whole(running):
    _, http = running
    key = await project(http, instructions="Short sentences.")
    assert (await http.patch(f"/v1/projects/{key}", json={"archived": True})).json()["archivedAt"]
    assert await names(http) == [] and await names(http, archived=True) == ["Lantern walk"]
    back = (await http.patch(f"/v1/projects/{key}", json={"archived": False})).json()
    assert back["archivedAt"] is None and back["instructions"] == "Short sentences."


async def test_instructions_have_a_limit_and_a_description_can_be_taken_away(running):
    _, http = running
    key = await project(http, description="For the pier.")
    assert (await http.patch(f"/v1/projects/{key}", json={"instructions": "x" * 8001})).status_code == 400
    assert (await http.patch(f"/v1/projects/{key}", json={"instructions": "x" * 8000})).status_code == 200
    changed = (await http.patch(f"/v1/projects/{key}", json={"description": None, "name": None})).json()
    assert changed["description"] is None and changed["name"] == "Lantern walk"
    assert (await http.patch("/v1/projects/none", json={"pinned": True})).status_code == 404


async def test_context_is_added_and_taken_out_without_deleting_it(running, tmp_path):
    app, http = running
    key, other = await project(http), await project(http, "Other")
    manual, pier = await document(app, "Lantern manual", "Trim the wick."), await recording(app, "Pier planning", "Hello.")
    idea = (await http.post("/v1/ideas", json={"title": "Paper boats", "projectId": key})).json()
    assert idea["projectId"] == key
    file = tmp_path / "plan.txt"
    file.write_text("The walk starts at the pier.")
    path = f"/v1/projects/{key}/context"
    assert (await http.post(path, json={"kind": "file", "id": manual})).status_code == 201
    assert (await http.post(path, json={"kind": "recording", "id": pier})).status_code == 201
    for where in (path, path, f"/v1/projects/{other}/context"):          # the same file again is the same source
        assert (await http.post(where, json={"sourceKind": "file", "uri": str(file)})).status_code == 201
    items = {i["name"]: i for i in (await http.get(path)).json()["items"]}
    assert set(items) == {"Lantern manual", "Pier planning", "Paper boats", "plan.txt"}
    assert items["plan.txt"]["bytes"] == 28 and items["Pier planning"]["state"] == "ready" and items["Lantern manual"]["passages"] == 1
    assert (await http.get(f"/v1/projects/{key}")).json()["counts"] == {"sessions": 0, "files": 2, "recordings": 1, "ideas": 1, "reminders": 0, "memory": 0}
    for kind, item in (("file", manual), ("recording", pier), ("idea", idea["id"]), ("idea", idea["id"])):
        assert (await http.delete(f"{path}/{kind}/{item}")).status_code == 204
    assert [i["name"] for i in (await http.get(path)).json()["items"]] == ["plan.txt"]
    assert len(await fetch(app, "SELECT 1 FROM sources")) == 2 and len(await fetch(app, "SELECT 1 FROM meetings")) == 1
    for body in ({"id": "nothing"}, {"kind": "recording", "id": "nothing"}):
        assert (await http.post(path, json=body)).status_code == 404
    talk = await recording(app, "A conversation", origin="wake")
    assert (await http.post(path, json={"kind": "recording", "id": talk})).status_code == 404
    assert (await http.post(path, json={"kind": "idea"})).status_code == 400


async def test_a_reminder_is_set_in_a_project_and_is_an_ordinary_one(running):
    app, http = running
    key, other = await project(http), await project(http, "Other")
    at = datetime.now(UTC) + timedelta(days=1)
    made = await http.post(f"/v1/projects/{key}/reminders", json={"text": " Ask about\nthe paper ", "dueAt": at.isoformat()})
    assert made.status_code == 201 and made.json()["text"] == "Ask about the paper" and made.json()["state"] == "scheduled"
    assert [r["id"] for r in (await http.get(f"/v1/projects/{key}/reminders")).json()["items"]] == [made.json()["id"]]
    assert (await http.get(f"/v1/projects/{other}/reminders")).json()["items"] == []
    assert [r["id"] for r in (await http.get("/v1/reminders")).json()["items"]] == [made.json()["id"]]
    for body in ({"text": "x", "dueAt": (at - timedelta(days=2)).isoformat()}, {"text": " ", "dueAt": at.isoformat()}, {"text": "x", "dueAt": "2030-01-01T10:00:00"}):
        assert (await http.post(f"/v1/projects/{key}/reminders", json=body)).status_code == 400
    await http.delete(f"/v1/projects/{key}")
    assert [r["state"] for r in (await http.get("/v1/reminders")).json()["items"]] == ["scheduled"]
    assert await fetch(app, "SELECT project_id FROM reminders") == [(None,)]


async def test_deleting_takes_the_sessions_and_leaves_the_files(running):
    app, http = running
    key, other = await project(http, instructions="Short."), await project(http, "Other")
    manual, pier = await document(app, "Lantern manual", "Trim the wick."), await recording(app, "Pier planning", "Hello.")
    for kind, item in (("file", manual), ("recording", pier)):
        await http.post(f"/v1/projects/{key}/context", json={"kind": kind, "id": item})
    for where in (key, other, None):
        await do(app, "INSERT INTO ask_runs (id, thread_id, question, project_id) VALUES (gen_random_uuid(), gen_random_uuid(), 'q', %s)", where)
    assert (await http.delete(f"/v1/projects/{key}")).status_code == 204
    assert (await http.get(f"/v1/projects/{key}")).status_code == 404 and await names(http) == ["Other"]
    assert {p for (p,) in await fetch(app, "SELECT project_id FROM ask_runs")} == {other, None}
    assert len(await fetch(app, "SELECT 1 FROM sources")) == 1 and await fetch(app, "SELECT project_id FROM meetings") == [(None,)]


async def test_two_people_never_see_each_others_projects(tenant_engine):
    http, _, as_user = tenant_engine
    ann, bob = as_user("ann"), as_user("bob")
    key = await project(http, headers=ann)
    assert (await http.get("/v1/projects", headers=bob)).json()["items"] == []
    for method, path in (("GET", ""), ("GET", "/context"), ("GET", "/reminders"), ("PATCH", "")):
        assert (await http.request(method, f"/v1/projects/{key}{path}", headers=bob, json={"pinned": True} if method == "PATCH" else None)).status_code == 404
    await http.delete(f"/v1/projects/{key}", headers=bob)
    assert (await http.get(f"/v1/projects/{key}", headers=ann)).status_code == 200


@pytest.mark.parametrize("mode, status", [("personal", 200), ("ideascribe", 200), ("senior_care", 403), ("classroom", 403)])
async def test_what_is_new_is_in_two_products_only(running, monkeypatch, mode, status):
    from app.local.routers import ask as routes
    _, http = running
    key = await project(http)
    monkeypatch.setattr(routes, "product_mode", lambda _app: mode)
    assert (await http.get(f"/v1/projects/{key}/context")).status_code == status
    assert (await http.get("/v1/projects")).status_code == 200          # as before
