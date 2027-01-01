"""The trace that is under way (VOX-OBS-001): a voice turn, a run of the agents, or a scheduled job.

    current()                      the trace of what runs now, or None
    current().add(kind, ...)       a step of it that is over
    begin(app, turn...)            a voice turn was heard; closed by the store that every voice turn goes through, so the
                                   engine's own microphone and a client elsewhere have the same trace
    running(app, run_id)           the steps of a run, for what the run calls
    job(app, name)                 scheduled work, as a block

The trace travels with the task, so background work that a turn started keeps adding to it.
"""
from __future__ import annotations

import contextlib
import contextvars
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from app.local import cause
from app.local.observability import spans
from app.local.observability.tracer import NoTracer, tracer


def now_ms() -> int:
    return int(time.monotonic() * 1000)


class Trace:
    """`of` is the identifier of the turn, run or job; `joins` go on each of its spans."""

    def __init__(self, emit: Callable[..., None], of: str, *, run_id: str | None = None, **joins: Any) -> None:
        self._emit, self._trace, self._run_id = emit, spans.trace_id(of), run_id
        self._started, self._began = datetime.now(UTC), now_ms()
        self._joins, self._said = joins, 0
        self.instructions_version: str | None = None

    @property
    def joins(self) -> dict[str, Any]:
        """The identifiers that another record of the same work carries: `trace`, and `turn` or `run`."""
        return {"trace": self._trace, **self._joins}

    def add(self, kind: str, *, name: str | None = None, since_ms: int | None = None, duration_ms: int = 0,
            status: str = "ok", **attributes: Any) -> None:
        """A step that is over; `since_ms` is the now_ms() of its start."""
        now = now_ms()
        took = now - since_ms if since_ms is not None else duration_ms
        # Counted from the start of the trace, and a microsecond later than the step said before it: steps that
        # begin in the same millisecond keep their order.
        self._said += 1
        began = self._started + timedelta(milliseconds=now - took - self._began, microseconds=self._said)
        self._emit(trace=self._trace, kind=kind, name=name, started_at=began, duration_ms=took, status=status, run_id=self._run_id,
                   attributes={**attributes, **self._joins})

    def model_call(self, model: str, *, status: str = "ok", **attributes: Any) -> None:
        self.add("model_call", status=status, model=model,
                 instructions_version=self.instructions_version, **attributes)


class TurnTrace(Trace):
    def __init__(self, emit: Callable[..., None], turn_id: str, session_id: str, policy) -> None:
        super().__init__(emit, turn_id, turn=turn_id, session=session_id)
        self._policy = {"mode": getattr(policy, "mode", None), "policy_version": getattr(policy, "policy_version", None)}
        self._over = False
        self.route = "scripted"             # until something else takes the turn
        self.first_token_ms: int | None = None      # from its beginning to the first word of a model, if one answered

    def model_call(self, model: str, *, status: str = "ok", **attributes: Any) -> None:
        super().model_call(model, status=status, **attributes)
        if (after := attributes.get("first_token_ms")) is not None and self.first_token_ms is None:
            self.first_token_ms = max(0, now_ms() - self._began - (attributes.get("duration_ms") or 0) + after)

    def routed(self, route: str, *, since_ms: int | None = None) -> None:
        self.route = route
        self.add("route", since_ms=since_ms, route=route)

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


_current: contextvars.ContextVar[Trace | None] = contextvars.ContextVar("voxscribe_trace", default=None)


def current() -> Trace | None:
    return _current.get()


def begin(app, *, turn_id: str, session_id: str, text: str, policy, since_ms: int) -> None:
    """A turn was heard: `since_ms` is when its words were taken up. Its trace is current from here on."""
    cause.of_turn(turn_id, session_id)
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


@contextlib.contextmanager
def running(app, run_id: str, *, session: str | None = None, turn: str | None = None):
    """While a run's step is taken, what it calls adds to the run's trace. The run's own steps are the lane's. `session`, `turn`: what began it."""
    sink = tracer(app)
    known = not isinstance(sink, NoTracer) and spans.is_id(run_id)
    token = _current.set(Trace(sink.emit, run_id, run_id=run_id, run=run_id) if known else None)
    try:
        with cause.because(cause.RUN, run_id, session=session, turn=turn):
            yield
    finally:
        _current.reset(token)


@contextlib.asynccontextmanager
async def job(app, name: str, *, of: str | None = None):
    """Work with a trace of its own: scheduled, or a question to Ask, whose identifier is `of`. What it raises goes on;
    the trace says that it failed."""
    sink, of, status = tracer(app), of or str(uuid.uuid4()), "ok"
    trace = None if isinstance(sink, NoTracer) else Trace(sink.emit, of)
    token, began, started = _current.set(trace), now_ms(), datetime.now(UTC)
    try:
        with cause.because(name, of):
            yield
    except BaseException as exc:
        status = "cancelled" if type(exc).__name__ == "CancelledError" else "failed"
        raise
    finally:
        _current.reset(token)
        sink.emit(trace=spans.trace_id(of), kind=spans.JOB, name=name, root=True, started_at=started, status=status,
                  duration_ms=now_ms() - began)
