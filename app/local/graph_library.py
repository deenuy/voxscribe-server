"""The one module that imports LangGraph. A run's graph (agents/graph.py) and the tools' (tool_graphs/) use it here.

    compiled(channels, nodes, edges, after, stop)   a graph whose every edge is named beforehand
    walk(graph, start, max_steps)                   take steps until it stops; StepsExhausted past the bound
    StateGraph, Send, Command, interrupt, ...       for long work, whose graph is written out (ask/work/)
    Checkpoints                                     what such a graph made until now, in our own database and in the tenant's scope
    run(graph, start, thread, ...)                  take it up where it was, until it ends or waits for a person

The library decides what follows what and nothing else: it is given no model and no tool. It brings a client that can send traces to a hosted service when a variable in the
environment says so. That is switched off here before the import, whatever the environment says, and
again around every call. tests/agents/test_graph.py proves that nothing connects anywhere.
"""
from __future__ import annotations

import os

for _name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_name] = "false"

from collections.abc import Awaitable, Callable, Iterable, Mapping  # noqa: E402
from typing import Any  # noqa: E402

from langgraph.checkpoint.base import (  # noqa: E402
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    CheckpointTuple,
    get_checkpoint_metadata,
)
from langgraph.config import get_stream_writer  # noqa: E402
from langgraph.errors import GraphRecursionError  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import Command, RetryPolicy, Send, interrupt  # noqa: E402
from langsmith import tracing_context  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

__all__ = ["END", "START", "STOP", "Checkpoints", "Command", "RetryPolicy", "Send", "StateGraph", "StepsExhausted", "compiled", "get_stream_writer", "interrupt", "known", "run", "walk"]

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


# ── long work ────────────────────────────────────────────────────────────────


class Checkpoints(BaseCheckpointSaver):
    """The state of a graph after each step, in the table `work_checkpoints` of the tenant (migration 049). The library's own saver for PostgreSQL
    opens its own connections and knows no tenant, so erase, export and isolation would pass it by. `of`: whose graphs these are, which
    names the tables and the column of the thread: "work" (work_checkpoints, work_writes, work_id) or "routine" with "run" (migration 074)."""

    KEEP = 4            # of each graph and each graph inside it: enough to go on, and not a history of what a person asked

    def __init__(self, pool, of: str = "work", thread: str = "work") -> None:
        super().__init__()
        self._pool = pool
        self._points, self._writes, self._key = f"{of}_checkpoints", f"{of}_writes", f"{thread}_id"     # named by this program, never by a caller

    @staticmethod
    def _where(config) -> tuple[str, str, str | None]:
        c = config["configurable"]
        return c["thread_id"], c.get("checkpoint_ns", ""), c.get("checkpoint_id")

    async def aget_tuple(self, config):
        work, ns, at = self._where(config)
        async with self._pool.connection() as conn:
            row = await (await conn.execute(f"SELECT id, parent, kind, body, metadata FROM {self._points} WHERE {self._key} = %s AND ns = %s AND (%s::text IS NULL OR id = %s) ORDER BY id DESC LIMIT 1", (work, ns, at, at))).fetchone()
            if row is None:
                return None
            writes = await (await conn.execute(f"SELECT task, channel, kind, body FROM {self._writes} WHERE {self._key} = %s AND ns = %s AND checkpoint = %s ORDER BY task, idx", (work, ns, row[0]))).fetchall()
        here = {"configurable": {"thread_id": work, "checkpoint_ns": ns, "checkpoint_id": row[0]}}
        before = {"configurable": {"thread_id": work, "checkpoint_ns": ns, "checkpoint_id": row[1]}} if row[1] else None
        return CheckpointTuple(here, self.serde.loads_typed((row[2], bytes(row[3]))), row[4], before, [(t, c, self.serde.loads_typed((k, bytes(b)))) for t, c, k, b in writes])

    async def alist(self, config, *, filter=None, before=None, limit=None):  # noqa: A002 - the library's name for it
        if config is None:
            return
        work, ns, _ = self._where(config)
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(f"SELECT id FROM {self._points} WHERE {self._key} = %s AND ns = %s AND (%s::text IS NULL OR id < %s) ORDER BY id DESC LIMIT %s",
                                             (work, ns, *([before["configurable"]["checkpoint_id"]] * 2 if before else [None, None]), limit or 50))).fetchall()
        for (at,) in rows:
            found = await self.aget_tuple({"configurable": {"thread_id": work, "checkpoint_ns": ns, "checkpoint_id": at}})
            if found is not None and all(found.metadata.get(k) == v for k, v in (filter or {}).items()):
                yield found

    async def aput(self, config, checkpoint, metadata, new_versions):
        work, ns, before = self._where(config)
        kind, body = self.serde.dumps_typed(checkpoint)
        async with self._pool.connection() as conn:
            await conn.execute(f"INSERT INTO {self._points} ({self._key}, ns, id, parent, kind, body, metadata) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT ({self._key}, ns, id) DO UPDATE SET body = excluded.body, metadata = excluded.metadata",
                               (work, ns, checkpoint["id"], before, kind, body, Jsonb(get_checkpoint_metadata(config, metadata))))
            for table, column in ((self._writes, "checkpoint"), (self._points, "id")):
                await conn.execute(f"DELETE FROM {table} WHERE {self._key} = %s AND ns = %s AND {column} < (SELECT min(id) FROM (SELECT id FROM {self._points} WHERE {self._key} = %s AND ns = %s ORDER BY id DESC LIMIT %s) kept)",
                                   (work, ns, work, ns, self.KEEP))
            await conn.commit()
        return {"configurable": {"thread_id": work, "checkpoint_ns": ns, "checkpoint_id": checkpoint["id"]}}

    async def aput_writes(self, config, writes, task_id, task_path=""):
        work, ns, at = self._where(config)
        async with self._pool.connection() as conn:
            for n, (channel, value) in enumerate(writes):
                kind, body = self.serde.dumps_typed(value)
                await conn.execute(f"INSERT INTO {self._writes} ({self._key}, ns, checkpoint, task, idx, channel, kind, body) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT ({self._key}, ns, checkpoint, task, idx)"
                                   " DO UPDATE SET channel = excluded.channel, kind = excluded.kind, body = excluded.body", (work, ns, at, task_id, WRITES_IDX_MAP.get(channel, n), channel, kind, body))
            await conn.commit()

    async def adelete_thread(self, thread_id: str) -> None:
        async with self._pool.connection() as conn:
            for table in (self._writes, self._points):
                await conn.execute(f"DELETE FROM {table} WHERE {self._key} = %s", (thread_id,))
            await conn.commit()


async def run(graph, start: Any, *, thread: str, max_steps: int, at_once: int, heard: Callable[[dict], Awaitable[None]]) -> tuple[dict, list]:
    """(the state, what a person is asked). `start` None goes on after the last step that was stored; a Command with `resume` goes on with a person's answer.
    `heard` gets what a step says while it runs (get_stream_writer). Each step is stored before the next one begins."""
    config = {"configurable": {"thread_id": thread}, "recursion_limit": max_steps, "max_concurrency": at_once, "callbacks": []}
    with tracing_context(enabled=False):
        try:
            async for _where, event in graph.astream(start, config, stream_mode="custom", subgraphs=True, durability="sync"):
                await heard(event)
            state = await graph.aget_state(config)
        except GraphRecursionError:
            raise StepsExhausted from None
    return state.values, [i.value for t in state.tasks for i in t.interrupts]


async def known(graph, thread: str) -> tuple[bool, bool]:
    """(whether something of this thread is stored, so that it goes on and does not begin; whether it waits for a person)."""
    with tracing_context(enabled=False):
        state = await graph.aget_state({"configurable": {"thread_id": thread}})
    return bool(state.values), any(t.interrupts for t in state.tasks)
