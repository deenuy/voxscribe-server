"""The runner port: what the API asks of the code that executes runs (PL85).

The stored rows are the whole truth. The API writes them and then calls notify(), a hint that
something about a run (or, with None, about an agent or the tenant's switch) has changed; the runner
reads the rows and acts. So a hint that is lost costs time and never correctness, and an engine with
no runner still queues, cancels and decides.

The runner is app.state.agent_runner. notify() is called on the event loop inside the tenant's
scope, after the change is committed; it must return at once (start a task, which inherits the scope).
"""
from __future__ import annotations

from typing import Protocol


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
