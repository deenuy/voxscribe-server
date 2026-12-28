"""What was approved is what the first-party servers offer (VOX-TLS-022). When a server or its
libraries change a definition, the first test fails: read the change, then put the new digest in app/local/connectors/catalog.py."""
from __future__ import annotations

import sys

import pytest

pytest.importorskip("mcp")
from mcp import Client  # noqa: E402

from app.local.connectors import catalog, client  # noqa: E402
from app.local.connectors.servers import calc_server, weather_server  # noqa: E402
from app.local.connectors.supervisor import ROOT  # noqa: E402
from app.local.tools import calc, weather  # noqa: E402
from app.local.tools.registry import default_registry  # noqa: E402

SERVERS = {"calculator": calc_server.build(), "weather": weather_server.build(weather.OpenMeteo())}
OURS = [c for c in catalog.CONNECTORS if not c.service]


def test_a_service_somebody_else_runs_is_the_library_and_nothing_else():
    assert [c.name for c in catalog.CONNECTORS if c.service] == ["books"]
    assert {c.name for c in OURS} == set(SERVERS)


@pytest.mark.parametrize("connector", OURS, ids=lambda c: c.name)
async def test_every_first_party_tool_matches_the_definition_that_was_approved(connector):
    async with Client(SERVERS[connector.name], mode="legacy") as session:
        listed = {t.name: t.model_dump(by_alias=True, exclude_none=True, mode="json")
                  for t in (await session.list_tools()).tools}
    assert {t.remote: catalog.problem(t, listed) for t in connector.tools} == dict.fromkeys(listed), (
        f"read what changed, then approve: { {n: catalog.definition_digest(d) for n, d in listed.items()} }")


@pytest.mark.parametrize("connector", OURS, ids=lambda c: c.name)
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


def test_a_change_of_the_calculators_error_codes_is_noticed():
    assert set(catalog.CONNECTORS[0].errors) == {calc.INVALID, calc.DIVISION_BY_ZERO, calc.OUT_OF_RANGE}


async def test_a_server_started_by_hand_stops_with_its_session():
    command = [sys.executable, "-m", "app.local.connectors.servers.calc_server"]
    async with client.open_session(command, env={}, cwd=ROOT) as session:
        assert set(await session.list_tools()) == {"evaluate"}
    assert session.process.exit_code == 0
