"""The shape every tool's graph has, drawn with LangGraph (app/local/graph_library.py).

    understand ──> do ──> check ──> say
        │           ^       │
        │           └───────┤  once more, another way
        └──> ask <──────────┘  one missing detail; the person's next words come back to `understand`

    understand   the person's words become the tool's arguments, by rule
    ask          one question, asked once, when a detail is missing. The graph ends and waits
    do           the call, through the tool runtime: permission, arguments, time limit, audit row
    check        whether it answers the question; it may send `do` to try another way, a bounded number of times
    say          the sentences. A claim is the record's own line; each sentence still passes the gate

A tool gives a function for each step and may add steps of its own with their edges (Graph.more). A step
returns the name of the next one. No step asks a model unless the tool's page says so.

The runtime (app/local/tools/runtime.py) stays the only way a tool runs, so a graph can add no permission.
Each step leaves a span in the trace of the turn or the run (app/local/observability/trace.py). Logs and spans
carry the tool, the steps and the time: never a word of the person or of a result.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, TypedDict

from app.local import cards
from app.local.observability import trace as traces
from app.local.tools.runtime import CallContext, ToolOutcome

log = logging.getLogger("app.local.tool_graphs")

UNDERSTAND, ASK, DO, CHECK, SAY = "understand", "ask", "do", "check", "say"
END = "end"

_EDGES: dict[str, tuple[str, ...]] = {
    UNDERSTAND: (ASK, DO, SAY), ASK: (), DO: (CHECK,), CHECK: (DO, ASK, SAY), SAY: ()}
MAX_STEPS = 16


@dataclass
class Talk:
    """What the steps of one question share."""

    app: Any
    ctx: CallContext
    words: str                                          # the person's, of this turn
    args: dict[str, Any] = field(default_factory=dict)
    outcome: ToolOutcome | None = None
    tries: int = 0                                      # calls made
    asked: bool = False                                 # the one question was asked
    waits: bool = False                                 # the next turn may answer it
    lent: Any = None                                    # what the caller lends the steps, such as a writer
    said: list[str] = field(default_factory=list)
    path: list[str] = field(default_factory=list)


Step = Callable[[Talk], Awaitable[str]]


class _Channels(TypedDict):
    talk: Talk
    next: str


@dataclass(frozen=True)
class Graph:
    """route     what the turn's route is called, for the client and the log
    tools     the records it may call (app/local/tools/builtin.py)
    asks      (app, words) -> the first arguments, or None when this is no question for the tool. A rule
    answers   (words) -> whether these words can answer the question of `ask`; else the turn goes on
    steps     a function for each step
    more      edges beside those of the common shape
    asks_back False for a tool that never needs to ask: it has no such step
    within_s  the longest the whole graph may take. Past it: late
    first     (arguments) -> a line said at once, for a tool that takes more than a moment"""

    route: str
    tools: tuple[str, ...]
    asks: Callable[[Any, str], dict | None]
    answers: Callable[[str], bool]
    steps: Mapping[str, Step]
    late: str
    more: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    within_s: float = 8.0
    asks_back: bool = True
    first: Callable[[dict], str] | None = None

    @cached_property
    def edges(self) -> dict[str, tuple[str, ...]]:
        names = {*_EDGES, *self.more} - (set() if self.asks_back else {ASK})
        return {n: tuple(f for f in dict.fromkeys((*_EDGES.get(n, ()), *self.more.get(n, ()))) if f in names)
                for n in sorted(names)}

    @cached_property
    def _compiled(self):
        from app.local import graph_library as library  # here, so an engine without it still starts

        def node(name: str, step: Step):
            async def run(channels: _Channels) -> dict:
                talk, began, how = channels["talk"], traces.now_ms(), "failed"
                talk.path.append(name)
                try:
                    follows = await step(talk)
                    how = "ok"
                except asyncio.CancelledError:
                    how = "cancelled"
                    raise
                finally:
                    if (trace := traces.current()) is not None:
                        trace.add("step", name=name, since_ms=began, status=how, route=self.route, tries=talk.tries)
                return {"talk": talk, "next": follows}
            return run

        return library.compiled(_Channels, {n: node(n, self.steps[n]) for n in self.edges}, self.edges,
                                lambda c: library.STOP if c["next"] == END else c["next"])

    async def run(self, talk: Talk) -> Talk:
        """Take the steps from `understand` to the end. Whatever goes wrong, there is a sentence."""
        from app.local import graph_library as library

        started, how = time.monotonic(), "ok"
        try:
            async with asyncio.timeout(self.within_s):
                await library.walk(self._compiled, {"talk": talk, "next": UNDERSTAND}, max_steps=MAX_STEPS)
        except Exception as exc:  # noqa: BLE001 - a person who asked gets an answer
            how = "late" if isinstance(exc, TimeoutError) else type(exc).__name__
            talk.said, talk.waits = [self.late], False
            cards.show(cards.Trouble(reasonCode=how))
        log.info("tool graph: route=%s steps=%s tries=%d end=%s ms=%d", self.route, ",".join(talk.path), talk.tries,
                 how, int((time.monotonic() - started) * 1000))
        return talk
