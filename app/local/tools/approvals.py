"""What binds a run's call to the person's yes (VOX-TLS-004 item 10, VOX-AGT-006 item 5).

The tool runtime asks take() before it executes any call of a run. A write, and a read whose text
would leave the device after the run read private content, need an unused approval of that run whose
role, tool, record version and argument digest equal the call's. Taking it uses it up, in one
statement, so two calls never share one. Whether private content was read is the stored run's word,
not the caller's. Anything that cannot be checked is refused.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.local import tenancy
from app.local.agents import records
from app.local.agents.store import AgentStore
from app.local.tools.labels import must_be_proposed
from app.local.tools.runtime import RunCall
from app.local.tools.spec import ToolSpec, args_digest

log = logging.getLogger("app.local.tools.approvals")

APPROVAL_MISSING = "approval_missing"
APPROVAL_UNREADABLE = "approval_unreadable"
RUN_NOT_RUNNING = "run_not_running"
ISOLATION_OFF = "isolation_off"


async def take(app, spec: ToolSpec, args: Mapping[str, Any],
               call: RunCall) -> tuple[str | None, records.Proposal | None]:
    """(why the call is refused, or None; the approval it used, or None when it needs none)."""
    try:
        store = AgentStore.for_app(app)
        run = await store.run(call.run_id)
        if run is None or run.state != records.RUNNING:
            return RUN_NOT_RUNNING, None
        if spec.side_effect == "read" and not must_be_proposed(spec, run.private_read):
            return None, None
        if spec.side_effect == "irreversible" and not app.state.store.pool.enforced:
            return ISOLATION_OFF, None
        approval = await store.take_approval(run.id, call.agent, spec.name, spec.version,
                                             args_digest(args))
    except tenancy.TenantRequiredError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed: what cannot be checked does not run
        log.error("approvals: not readable tool=%s error=%s", spec.name, type(exc).__name__)
        return APPROVAL_UNREADABLE, None
    return (None, approval) if approval is not None else (APPROVAL_MISSING, None)


async def executed(app, approval: records.Proposal, call_id: str) -> None:
    """Tie the approval to its receipt. The receipt is already written, so a failure here loses
    only the cross-reference."""
    try:
        await AgentStore.for_app(app).finish_execution(approval.id, call_id, executed=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("approvals: receipt not tied to proposal=%s error=%s", approval.id,
                    type(exc).__name__)
