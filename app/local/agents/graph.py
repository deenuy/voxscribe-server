"""The shape of a run as a LangGraph graph. The only module that imports langgraph.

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
It is given no model, no tool and no checkpointer: a step's state is saved by the step, so the graph
ends where a run waits and is entered again at the saved step.

The library brings a client that can send traces to a hosted service when a variable in the
environment says so. That is switched off here before the import, whatever the environment says, and
again around every call. tests/agents/test_graph.py proves that nothing connects anywhere.
"""
from __future__ import annotations

import os

for _name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_name] = "false"

from collections.abc import Awaitable, Callable  # noqa: E402
from typing import TypedDict  # noqa: E402

from langgraph.errors import GraphRecursionError  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langsmith import tracing_context  # noqa: E402

from app.local.agents import state as s  # noqa: E402

STOP = "stop"       # the run waits or has ended: leave the graph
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


class StepsExhausted(RuntimeError):
    """The run took more steps than its limits can add up to."""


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


def _compile(step: Step):
    graph = StateGraph(_Channels)
    for name in EDGES:
        graph.add_node(name, _node(name, step))
    graph.add_conditional_edges(START, _after, {**{name: name for name in EDGES}, STOP: END})
    for name, follows in EDGES.items():
        graph.add_conditional_edges(name, _after, {**{n: n for n in follows}, STOP: END})
    return graph.compile()


async def walk(run: s.RunState, step: Step, *, max_steps: int) -> None:
    """Take steps from run.next until one says stop (returns False) or the run is at its end.
    `step(name, run)` changes `run` in place."""
    with tracing_context(enabled=False):
        try:
            await _compile(step).ainvoke({"run": run, "go": True},
                                         {"recursion_limit": max_steps, "callbacks": []})
        except GraphRecursionError:
            raise StepsExhausted from None
