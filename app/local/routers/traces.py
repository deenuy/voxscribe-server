"""Where traces stand (VOX-OBS, VOX-CTL-004): what is stored, what waits for the viewer, whether the viewer
runs and, when nothing is sent although it does, why. Counts and codes only.

The viewer is optional (app/local/observability/sending.py). Without one, records are kept in the tenant's
schema all the same.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.local import tenancy
from app.local.observability import store
from app.local.observability.sending import sender
from app.local.observability.tracer import tracer

router = APIRouter(prefix="/v1/traces", tags=["traces"])

ViewerState = Literal["running", "stopped", "not_configured"]


class TraceStatus(BaseModel):
    viewer: ViewerState
    reason: Literal["key_lost", "credential_refused", "keychain_unavailable"] | None    # why nothing is sent to it
    checkedAt: datetime | None      # the last look at the viewer
    stored: int
    waiting: int                    # stored and not yet taken by the viewer
    oldestAt: datetime | None       # the oldest record kept
    removedUnsent: int              # removed by age or size before the viewer had them
    dropped: int                    # never stored since the engine started: the queue was full, or the store failed
    eraseOwed: bool                 # the viewer still holds traces from before an erase


async def viewer_state(app) -> ViewerState:
    viewer = sender(app)
    return "not_configured" if viewer is None else await viewer.state()


@router.get("/status", response_model=TraceStatus)
async def trace_status(request: Request) -> TraceStatus:
    app, tenant = request.app, tenancy.current_tenant()
    kept, viewer = await store.counts(app.state.store.pool), sender(app)
    return TraceStatus(
        viewer=await viewer_state(app), reason=viewer.reason(tenant) if viewer else None,
        checkedAt=viewer.checked_at if viewer else None, stored=kept.stored, waiting=kept.waiting,
        oldestAt=kept.oldest, removedUnsent=kept.removed_unsent, dropped=tracer(app).dropped,
        eraseOwed=viewer.erase_owed(tenant) if viewer else False)
