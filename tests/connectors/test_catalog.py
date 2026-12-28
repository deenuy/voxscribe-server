"""What was approved is what the first-party servers offer (VOX-TLS-022), and the library through the
whole path (VOX-TLS-016); PL84. When a server or its libraries change a definition, the first test fails:
read the change, then put the new digest in app/local/connectors/catalog.py."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")
from mcp import Client  # noqa: E402

from app.local.connectors import catalog, client, executor  # noqa: E402
from app.local.connectors.servers import books_server, calc_server, weather_server  # noqa: E402
from app.local.connectors.supervisor import OK, ROOT, Supervisor  # noqa: E402
from app.local.tools import builtin, calc, weather  # noqa: E402
from app.local.tools.registry import default_registry  # noqa: E402
from app.local.tools.runtime import CallContext  # noqa: E402
from tests.connectors.test_books_server import INJECTION, library  # noqa: E402, F401
from tests.voice.unit.tool_fakes import ToolPool, load_profile, settings  # noqa: E402

SERVERS = {"calculator": calc_server.build(), "weather": weather_server.build(weather.OpenMeteo()),
           "books": books_server.build(lambda: None)}


@pytest.mark.parametrize("connector", catalog.CONNECTORS, ids=lambda c: c.name)
async def test_every_first_party_tool_matches_the_definition_that_was_approved(connector):
    async with Client(SERVERS[connector.name], mode="legacy") as session:
        listed = {t.name: t.model_dump(by_alias=True, exclude_none=True, mode="json")
                  for t in (await session.list_tools()).tools}
    assert {t.remote: catalog.problem(t, listed) for t in connector.tools} == dict.fromkeys(listed), (
        f"read what changed, then approve: { {n: catalog.definition_digest(d) for n, d in listed.items()} }")


@pytest.mark.parametrize("connector", catalog.CONNECTORS, ids=lambda c: c.name)
async def test_the_engines_record_and_the_servers_schema_take_the_same_arguments(connector):
    registry = default_registry()
    async with Client(SERVERS[connector.name], mode="legacy") as session:
        listed = {t.name: t.input_schema for t in (await session.list_tools()).tools}
    for tool in connector.tools:
        ours, theirs = registry.get(tool.name).record()["args"], listed[tool.remote]
        assert set(ours["properties"]) == set(theirs["properties"])
        assert set(ours["required"]) == set(theirs.get("required", []))


def test_a_change_to_any_part_of_a_definition_changes_its_digest():
    plain = {"name": "a", "description": "b", "inputSchema": {"type": "object"}, "outputSchema": None}
    digests = {catalog.definition_digest(plain | change) for change in (
        {}, {"name": "x"}, {"description": "x"}, {"inputSchema": {"type": "string"}}, {"outputSchema": {}})}
    assert len(digests) == 5


def test_every_error_the_servers_word_has_a_code():
    books = next(c for c in catalog.CONNECTORS if c.name == "books").errors
    assert {books[books_server.UNAVAILABLE], books[books_server.NOT_FOUND], books[books_server.TOO_SLOW]} == {
        "unreachable", "not_found", "too_slow"}
    assert calc.DIVISION_BY_ZERO in catalog.CONNECTORS[0].errors


async def test_the_library_through_the_runtime_in_its_own_process(library):  # noqa: F811
    pool = ToolPool(privacy="offline")
    app = SimpleNamespace(state=SimpleNamespace(
        store=SimpleNamespace(pool=pool), settings=settings(), profile=load_profile("personal"),
        connectors=Supervisor(catalog.CONNECTORS, {"VOXSCRIBE_BOOKS_DATABASE_URL": library[1]})))
    ctx = CallContext(session_id=None, turn_id=None, task_id="run-1")
    try:
        found = await executor.run(app, builtin.BOOKS_FIND, {"query": "lighthouse", "limit": 10}, ctx)
        assert found.executed and found.result["result_count"] == 1
        assert "Lighthouse Keeping" in found.result["text"] and "Sealed" not in found.result["text"]
        assert "Private" not in found.result["text"] and found.spec.untrusted_result
        passage = await executor.run(app, builtin.BOOKS_PASSAGES, {"query": "stranger"}, ctx)
        assert INJECTION in passage.result["text"] and INJECTION not in passage.line
        hidden = [await executor.run(app, builtin.BOOKS_DETAILS, {"book_id": n}, ctx) for n in (3, 4, 999)]
        assert {(h.status, h.error_code) for h in hidden} == {("failed", "not_found")}
        assert app.state.connectors.state("books", None) == (OK, OK)
        assert {r["connector"] for r in pool.tool_calls} == {"books"}
        assert "lighthouse" not in str(pool.tool_calls).lower() and INJECTION not in str(pool.tool_calls)
    finally:
        await app.state.connectors.close()


async def test_a_server_started_by_hand_stops_with_its_session():
    command = [sys.executable, "-m", "app.local.connectors.servers.calc_server"]
    async with client.open_session(command, env={}, cwd=ROOT) as session:
        assert set(await session.list_tools()) == {"evaluate"}
    assert session.process.exit_code == 0
