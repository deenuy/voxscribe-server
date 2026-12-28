"""A connector the person added (connectors/added.py). Its profile is made from what they ticked."""
from __future__ import annotations

import time

from app.local.connectors.added import Added, AddedConnectors
from app.local.tool_graphs import added as graph
from app.local.tool_pages.contracts import Connection, Example, Profile, Setting, Verified

PREFIX = "added-"


async def profile(app, tool_id: str) -> tuple[Profile, Added] | None:
    own = await AddedConnectors.for_app(app).one(tool_id.removeprefix(PREFIX)) if tool_id.startswith(PREFIX) else None
    if own is None:
        return None

    async def settings(_app) -> list[Setting]:
        return [Setting("Tools the assistant may use", ", ".join(t.name for t in own.tools if t.enabled) or None)]

    async def verify(_app) -> list[Verified]:
        began = time.monotonic()
        why = await AddedConnectors.for_app(app).check(own.id)
        return [Verified(own.title, why is None, why, None, int((time.monotonic() - began) * 1000))]

    asks = (Example(f"Ask {own.title} about "),) if graph.fitting(own.tools, "x") is not None else ()
    return Profile(tool_id, {}, "A tool that may change something is run only by you, on this page.", asks,
                   connection=lambda _app: Connection("mcp", "http" if own.local else "https", None, own.host, own.host,
                                                      "somebody_else" if own.local else "nobody"),
                   settings=settings, steps=lambda: graph.GRAPH.edges, verify=verify), own
