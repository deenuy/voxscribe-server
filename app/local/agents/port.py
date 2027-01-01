"""The runner port: what the API asks of the code that executes runs (app/local/agents/lane.py), and
the two seams a run has for other parts of the engine: its tracer and its memory.

The stored rows are the whole truth. The API writes them and then calls notify(), a hint that
something about a run (or, with None, about an agent or the tenant's switch) has changed; the runner
reads the rows and acts. So a hint that is lost costs time and never correctness, and an engine with
no runner still queues, cancels and decides.

The runner is app.state.agent_runner. notify() is called on the event loop inside the tenant's
scope, after the change is committed; it must return at once (start a task, which inherits the scope).
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from app.local.agents.records import Proposal
from app.local.agents.roles import agent_roles
from app.local.tools.registry import tool_registry

log = logging.getLogger("app.local.agents.port")


class AgentRunner(Protocol):
    @property
    def unavailable_reason(self) -> str | None:
        """None when runs execute; otherwise one plain sentence for the owner."""

    def notify(self, run_id: str | None) -> None:
        """A run, or with None an agent's state or the tenant's switch, has changed."""


class NoRunner:
    """The default: a run that is asked for stays queued."""

    unavailable_reason = "This version of the engine can record requests but cannot run them yet."

    def notify(self, run_id: str | None) -> None:
        return None


def agent_runner(app) -> AgentRunner:
    runner = getattr(app.state, "agent_runner", None)
    return runner if runner is not None else NoRunner()


def version_in_force(app, proposal: Proposal) -> str | None:
    """The version now of a proposal's tool for its role; None when the role may not use it."""
    role, spec = agent_roles(app).get(proposal.agent), tool_registry(app).get(proposal.tool)
    return spec.version if role is not None and spec is not None and role.may_use(spec.name) else None


class Tracer(Protocol):
    """What a run tells about its steps (VOX-OBS-001). app.state.run_tracer; the default keeps
    nothing. span() is called on the event loop after the step and has to return at once. It is
    given names, counts, codes, digests and identifiers only, never a text, but for `words`: what went in and came out, which
    is for a viewer on this machine and is not kept (observability/langfuse.py)."""

    def span(self, name: str, kind: str, *, run_id: str, duration_ms: int, status: str,
             attributes: dict[str, Any], words: tuple[Any, Any] | None = None) -> None:
        """kind: run, handoff, model_call, tool_call, proposal, review or delivery."""


class NoTracer:
    def span(self, name: str, kind: str, **_: Any) -> None:
        return None


def run_tracer(app) -> Tracer:
    return getattr(app.state, "run_tracer", None) or NoTracer()


def trace_run(app, run) -> None:
    """The run as a whole, once it is over, however it ended. Saying it twice keeps the first."""
    ends = run.finished_at and run.started_at
    try:
        run_tracer(app).span("run", "run", run_id=run.id, status=run.state,
                             duration_ms=int((run.finished_at - run.started_at).total_seconds() * 1000) if ends else 0,
                             attributes={"turn": run.turn_id, "session": run.session_id, "origin": run.origin_kind,
                                         "mode": "personal", "error_code": run.error_code,
                                         "model_calls": run.model_calls, "tool_calls": run.tool_calls,
                                         "handoffs": run.handoffs, "tokens": run.tokens})
    except Exception as exc:  # noqa: BLE001 - tracing never changes a run (VOX-OBS-004)
        log.warning("runs: span lost error=%s", type(exc).__name__)


# What one model call of a role may be given of the shared memory (VOX-AGT-013). app.state.run_memory,
# called as (app, run_id=, agent=, question=). Its answer has `pinned` (texts), and `trusted` and
# `untrusted` (items with `content` and `source_kind`). It writes the journal's memory record itself.
# With none set, runs have no memory.
RunMemory = Callable[..., Awaitable[Any]]


def run_memory(app) -> RunMemory | None:
    return getattr(app.state, "run_memory", None)
