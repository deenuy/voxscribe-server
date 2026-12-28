"""Run one tool on its tool server, from a terminal, for a developer.

    uv run python -m app.local.connectors.probe                                what is configured
    uv run python -m app.local.connectors.probe calc.evaluate '{"expression": "1 + 1"}'

It starts the real server process with the engine's own supervisor and settings, checks the approved
definition, makes the call and stops the process. It is not a way to use a tool: the product mode, the
network decision, the argument check and the audit row belong to the tool runtime and are not here. It
prints the answer, so use it with your own data only where you may see that data.
"""
from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping, Sequence

from app.local.config import Config
from app.local.connectors.catalog import CONNECTORS
from app.local.connectors.supervisor import ConnectorError, Supervisor


async def probe(argv: Sequence[str], env: Mapping[str, str]) -> int:
    servers = Supervisor([c for c in CONNECTORS if not c.service], env)
    if not argv:
        for c in CONNECTORS:
            state = "a service, asked through the engine" if c.service else (
                servers.off_reason(c.name) or "configured")
            print(f"{c.name}: {state};", ", ".join(t.name for t in c.tools))
        return 0
    found = [(c, t) for c in CONNECTORS for t in c.tools if t.name == argv[0]]
    if not found:
        print(f"no tool server serves {argv[0]}")
        return 2
    connector, tool = found[0]
    if connector.service:
        # Its credential is in a person's encrypted settings, and it is read from nowhere else.
        print(f"{connector.name} is a service of its own: ask through the engine")
        return 2
    try:
        failed, structured, text = await servers.call(
            connector.name, tool, json.loads(argv[1]) if len(argv) > 1 else {}, None, 30)
        print(text if failed else json.dumps(structured, indent=2, ensure_ascii=False))
        return int(failed)
    except ConnectorError as exc:
        print(f"{connector.name}: {exc.code}")
        return 1
    finally:
        await servers.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(probe(sys.argv[1:], Config.from_env().connector_env)))
