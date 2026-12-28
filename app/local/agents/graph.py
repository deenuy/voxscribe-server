"""The shape of a run as a LangGraph graph.

                    +--> researcher <---> tool
                    |        |  ^
    coordinator ----+--> bookhound <--> tool
        ^           |        |
        |           +--> writer
        |                    |
        +--------------------+          reviewer: a draft, or a proposal, before anybody sees it
                                        approval: where a run waits for the person's yes

Every line above is an edge that exists; a step that names any other next step fails. The work of
each step is the engine's own (app/local/agents/team.py); the library only decides what follows what.
A step's state is saved by the step, so the graph ends where a run waits and is entered again at the
saved step. The library itself is in app/local/graph_library.py, with its tracing forced off.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypedDict

from app.local import graph_library
from app.local.agents import state as s
from app.local.graph_library import STOP, StepsExhausted

__all__ = ["EDGES", "StepsExhausted", "walk"]

_WORKERS = ("researcher", "bookhound", "writer")

EDGES: dict[str, tuple[str, ...]] = {
    "coordinator": ("coordinator", *_WORKERS, "reviewer"),
    "researcher": ("researcher", s.TOOL, "coordinator", "reviewer"),
    "bookhound": ("bookhound", s.TOOL, "coordinator", "reviewer"),
    "writer": ("coordinator", "reviewer"),
    s.TOOL: (s.TOOL, "researcher", "bookhound", "reviewer"),
    "reviewer": (s.APPROVAL,),
    s.APPROVAL: (s.TOOL, "researcher", "bookhound"),
}

Step = Callable[[str, s.RunState], Awaitable[bool]]


class _Channels(TypedDict):
    run: s.RunState
    go: bool


def _node(name: str, step: Step):
    async def node(channels: _Channels) -> dict:
        run = channels["run"]
        go = await step(name, run)
        return {"run": run, "go": go}
    return node


def _after(channels: _Channels) -> str:
    return channels["run"].next if channels["go"] and channels["run"].next != s.END else STOP


async def walk(run: s.RunState, step: Step, *, max_steps: int) -> None:
    """Take steps from run.next until one says stop (returns False) or the run is at its end.
    `step(name, run)` changes `run` in place."""
    graph = graph_library.compiled(_Channels, {name: _node(name, step) for name in EDGES}, EDGES, _after)
    await graph_library.walk(graph, {"run": run, "go": True}, max_steps=max_steps)
