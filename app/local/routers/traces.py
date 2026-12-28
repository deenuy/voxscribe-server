"""Where traces stand (VOX-OBS, VOX-CTL-004): what is stored, what waits for the viewer, and whether
the viewer runs. Counts only.

The viewer is optional and is reached through app.state.trace_viewer (PL87), an object with
`async def state() -> "running" | "stopped"`. Without one it is not configured, and records are kept
in the tenant's schema all the same.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter(prefix="/v1/traces", tags=["traces"])

ViewerState = Literal["running", "stopped", "not_configured"]


class TraceStatus(BaseModel):
    viewer: ViewerState
    stored: int
    waiting: int                    # stored and not yet taken by the viewer
    oldestAt: datetime | None       # the oldest record kept


async def viewer_state(app) -> ViewerState:
    viewer = getattr(app.state, "trace_viewer", None)
    return "not_configured" if viewer is None else await viewer.state()


@router.get("/status", response_model=TraceStatus)
async def trace_status(request: Request) -> TraceStatus:
    async with request.app.state.store.pool.connection() as conn:
        stored, waiting, oldest = await (await conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE exported_at IS NULL), min(started_at)"
            " FROM trace_records")).fetchone()
    return TraceStatus(viewer=await viewer_state(request.app), stored=stored, waiting=waiting, oldestAt=oldest)
