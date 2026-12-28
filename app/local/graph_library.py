"""The one module that imports LangGraph. A run's graph (agents/graph.py) and the tools' (tool_graphs/) use it here.

    compiled(channels, nodes, edges, after, stop)   a graph whose every edge is named beforehand
    walk(graph, start, max_steps)                   take steps until it stops; StepsExhausted past the bound

The library decides what follows what and nothing else: it is given no model, no tool and no
checkpointer. It brings a client that can send traces to a hosted service when a variable in the
environment says so. That is switched off here before the import, whatever the environment says, and
again around every call. tests/agents/test_graph.py proves that nothing connects anywhere.
"""
from __future__ import annotations

import os

for _name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_name] = "false"

from collections.abc import Awaitable, Callable, Iterable, Mapping  # noqa: E402
from typing import Any  # noqa: E402

from langgraph.errors import GraphRecursionError  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langsmith import tracing_context  # noqa: E402

STOP = "stop"       # leave the graph


class StepsExhausted(RuntimeError):
    """More steps than the bound allows."""


def compiled(channels: type, nodes: Mapping[str, Callable[[Any], Awaitable[dict]]],
             edges: Mapping[str, Iterable[str]], after: Callable[[Any], str]):
    """`after` says which step is next, or STOP. A step that names one it has no edge to fails."""
    graph = StateGraph(channels)
    for name, node in nodes.items():
        graph.add_node(name, node)
    graph.add_conditional_edges(START, after, {**{name: name for name in nodes}, STOP: END})
    for name, follows in edges.items():
        graph.add_conditional_edges(name, after, {**{n: n for n in follows}, STOP: END})
    return graph.compile()


async def walk(graph, start: Mapping[str, Any], *, max_steps: int) -> dict:
    with tracing_context(enabled=False):
        try:
            return await graph.ainvoke(dict(start), {"recursion_limit": max_steps, "callbacks": []})
        except GraphRecursionError:
            raise StepsExhausted from None
