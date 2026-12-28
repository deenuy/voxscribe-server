"""An engine with made-up projects. The helpers of the tests of Ask are used as they are."""
from __future__ import annotations

from tests.ask.conftest import a_model_plans as a_model_plans
from tests.ask.conftest import do
from tests.ask.conftest import keys as keys
from tests.ask.conftest import running as running
from tests.ask.conftest import tenant_engine as tenant_engine


async def project(http, name: str = "Lantern walk", headers=None, **more) -> str:
    made = await http.post("/v1/projects", json={"name": name}, headers=headers or {})
    assert made.status_code == 201, made.text
    if more:
        assert (await http.patch(f"/v1/projects/{made.json()['id']}", json=more, headers=headers or {})).status_code == 200
    return made.json()["id"]


async def put_in(app, key: str, *sources: str) -> None:
    for source in sources:
        await do(app, "INSERT INTO project_sources (project_id, source_id) VALUES (%s, %s)", key, source)
