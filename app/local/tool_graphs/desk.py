"""Where a turn meets the tools' graphs: which one a question belongs to, and which one waits for an answer.

One ToolDesk per device or client session, asked by the turn router (app/local/turns/router.py) before the
one-call tools. To add a tool, write its graph and add it to GRAPHS. The first that knows the question wins.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.local.connectors.added import AddedConnectors
from app.local.tool_graphs import added, weather
from app.local.tool_graphs.shape import Graph, Talk
from app.local.tools.network import product_mode
from app.local.tools.registry import canonical_mode, tool_registry
from app.local.tools.runtime import CallContext

GRAPHS: tuple[Graph, ...] = (weather.GRAPH,)


@dataclass(frozen=True)
class Found:
    graph: Graph
    args: dict
    asked: bool = False         # it is the answer to the tool's own question


def find(app, text: str, only: Callable[[str], bool] | None = None) -> Found | None:
    """The first tool whose question this is. A tool the product mode does not have is no route there. `only` says of a record
    whether it may be thought of at all."""
    mode = canonical_mode(product_mode(app))
    for graph in GRAPHS:
        records = [tool_registry(app).get(name) for name in graph.tools]
        if only is not None and not all(map(only, graph.tools)):
            continue
        if all(r is not None and mode in r.modes for r in records) and (args := graph.asks(app, text)) is not None:
            return Found(graph, args)
    return None


class ToolDesk:
    def __init__(self, app) -> None:
        self._app = app
        self._waiting: dict[str | None, Found] = {}

    async def find(self, text: str, session_id: str | None) -> Found | None:
        """Whose question, or whose answer, these words are. A question that waited is dropped by any
        other words: it is asked once and never holds the conversation up."""
        waited = self._waiting.pop(session_id, None)
        if (new := find(self._app, text)) is not None:
            return new
        if added.may_be(text) and canonical_mode(product_mode(self._app)) == "personal":
            if (args := added.match(text, await AddedConnectors.for_app(self._app).all())) is not None:
                return Found(added.GRAPH, args)
        return waited if waited is not None and waited.graph.answers(text) else None

    def find_only(self, text: str, session_id: str | None, only: Callable[[str], bool]) -> Found | None:
        """The same for words typed on one tool's page. Its own question may wait for them; another tool's is dropped."""
        waited = self._waiting.pop(session_id, None)
        if (new := find(self._app, text, only)) is not None:
            return new
        return waited if waited is not None and all(map(only, waited.graph.tools)) and waited.graph.answers(text) else None

    async def answer(self, found: Found, text: str, ctx: CallContext) -> list[str]:
        talk = await found.graph.run(Talk(self._app, ctx, text, dict(found.args), asked=found.asked))
        if talk.waits:
            self._waiting[ctx.session_id] = Found(found.graph, dict(talk.args), asked=True)
        return talk.said

    def forget(self) -> None:
        self._waiting.clear()

    def session_closed(self, session_id: str) -> None:
        self._waiting.pop(session_id, None)
