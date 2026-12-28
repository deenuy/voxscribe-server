"""What the agent tests share: a clock, a recorder for events, seeds. Synthetic text only."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.local.agents import records as r
from app.local.agents.store import AgentStore
from app.local.tools.registry import default_registry

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
MARKER = "zebra-marker"            # in every request, argument and result a test writes
REMINDER = default_registry().get("reminder.create")
ARGS = {"text": MARKER, "fire_at": "2026-12-28T14:00:00+00:00", "when": "tomorrow at nine",
        "time_zone": "America/Toronto"}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **delta) -> None:
        self.now += timedelta(**delta)


async def running_run(store: AgentStore, agent: str = "researcher") -> r.Run:
    await store.set_enabled(True)
    await store.create_run(f"find the {MARKER}", origin_kind="typed")
    run = await store.claim_next()
    return await store.move_run(run.id, r.WAITING_APPROVAL, agent=agent)


async def waiting_proposal(store: AgentStore, run_id: str, **options) -> r.Proposal:
    return await store.propose(run_id, "researcher", REMINDER, ARGS,
                               reviewer_verdict=options.pop("verdict", r.PASSED), **options)


def in_force(proposal: r.Proposal) -> str:
    return REMINDER.version
