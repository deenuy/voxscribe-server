"""The trace of one voice turn (VOX-OBS-001, VOX-OBS-009): heard, route, tool, model, gate, first
sentence, and the turn itself when it is over.

The store that every voice turn goes through opens it (begin_turn) and closes it (flush_gate_records), so
the engine's own microphone and a client elsewhere have the same trace. In between, code that runs in the
turn finds it with `current()`. Background work that a turn started keeps adding to it.
"""
from __future__ import annotations

import contextvars
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from app.local.observability import spans
from app.local.observability.tracer import NoTracer, tracer


def now_ms() -> int:
    return int(time.monotonic() * 1000)


class TurnTrace:
    def __init__(self, emit: Callable[..., None], turn_id: str, session_id: str, policy) -> None:
        self._emit, self._trace = emit, spans.trace_id(turn_id)
        self._started, self._began = datetime.now(UTC), now_ms()
        self._joins = {"turn": turn_id, "session": session_id}
        self._policy = {"mode": getattr(policy, "mode", None), "policy_version": getattr(policy, "policy_version", None)}
        self._over = False
        self.route = "scripted"             # until something else takes the turn
        self.instructions_version: str | None = None

    def add(self, kind: str, *, since_ms: int | None = None, duration_ms: int = 0, status: str = "ok",
            **attributes: Any) -> None:
        """A step that is over; `since_ms` is the now_ms() of its start."""
        took = now_ms() - since_ms if since_ms is not None else duration_ms
        self._emit(trace=self._trace, kind=kind, duration_ms=took, status=status,
                   attributes={**attributes, **self._joins})

    def routed(self, route: str, *, since_ms: int | None = None) -> None:
        self.route = route
        self.add("route", since_ms=since_ms, route=route)

    def model_call(self, model: str, *, since_ms: int | None = None, status: str = "ok", **attributes: Any) -> None:
        self.add("model_call", since_ms=since_ms, status=status, model=model,
                 instructions_version=self.instructions_version, **attributes)

    def close(self, events: Sequence[Any], *, decision: str | None, category: str | None, ended: str) -> None:
        """The gate's evaluations and the turn as a whole. Once, however often it is called."""
        if self._over:
            return
        self._over = True
        for e in events:
            self.add("gate", duration_ms=e.cost_us // 1000, status=e.decision, decision=e.decision,
                     category=e.category, step=e.step_n, chars=e.candidate_len, cost_us=e.cost_us,
                     policy_version=e.policy_version, of=e.event)
        self._emit(trace=self._trace, kind=spans.TURN, root=True, started_at=self._started,
                   duration_ms=now_ms() - self._began, status=ended,
                   attributes={**self._joins, **self._policy, "route": self.route, "decision": decision,
                               "category": category, "ended": ended, "clauses": len(events)})


_current: contextvars.ContextVar[TurnTrace | None] = contextvars.ContextVar("voxscribe_turn_trace", default=None)


def current() -> TurnTrace | None:
    return _current.get()


def begin(app, *, turn_id: str, session_id: str, text: str, policy, since_ms: int) -> None:
    """A turn was heard: `since_ms` is when its words were taken up. Its trace is current from here on."""
    sink, turn = tracer(app), None
    if not isinstance(sink, NoTracer) and spans.is_id(turn_id):
        turn = TurnTrace(sink.emit, turn_id, session_id, policy)
        turn.add("heard", since_ms=since_ms, chars=len(text), words=len(text.split()))
    _current.set(turn)


def unanswered(app, *, turn_id: str, session_id: str, route: str) -> None:
    """A turn that is for the client's own voice to act on ("slower", "stop"): nothing was said and nothing
    was recorded of it but this."""
    if spans.is_id(turn_id):
        tracer(app).emit(trace=spans.trace_id(turn_id), kind=spans.TURN, root=True,
                         attributes={"turn": turn_id, "session": session_id, "route": route})
