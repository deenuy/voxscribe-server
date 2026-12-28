"""What the assistant did, step by step (VOX-OBS-001 item 8, VOX-CTL-004): names, codes, counts and times, and
never a word of what was said.

    GET /v1/traces               the newest turns, runs and jobs
    GET /v1/traces/{of}          all steps of one; `of` is the id of the turn or the run, or a trace's own id
    GET /v1/traces/status        how much is kept, and whether something was lost

The records are the engine's own (app/local/observability/). An outside viewer is not set up here.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from app.local.errors import NotFoundError
from app.local.observability import spans, store
from app.local.observability.tracer import tracer

router = APIRouter(prefix="/v1/traces", tags=["traces"])

ViewerState = Literal["running", "stopped", "not_configured"]


class TraceStatus(BaseModel):
    viewer: ViewerState
    stored: int
    waiting: int                    # not yet taken by an outside viewer; 0 while there is none
    oldestAt: datetime | None       # the oldest record kept
    dropped: int                    # never stored since the engine started: the queue was full, or the store failed


class Step(BaseModel):
    kind: str
    name: str
    status: str
    startedAt: datetime
    durationMs: int
    attributes: dict[str, Any]      # identifiers, codes and counts (app/local/observability/spans.py)


class Trace(Step):
    id: str
    steps: list[Step] = []          # in the order they began; empty in a list


class Traces(BaseModel):
    traces: list[Trace]


def _step(span: spans.Span) -> dict:
    return dict(kind=span.kind, name=span.name, status=span.status, startedAt=span.started_at,
                durationMs=span.duration_ms, attributes=span.attributes)


async def viewer_state(app) -> ViewerState:
    return "not_configured"


@router.get("/status", response_model=TraceStatus)
async def trace_status(request: Request) -> TraceStatus:
    kept = await store.counts(request.app.state.store.pool)
    return TraceStatus(viewer=await viewer_state(request.app), stored=kept.stored, waiting=0,
                       oldestAt=kept.oldest, dropped=tracer(request.app).dropped)


@router.get("", response_model=Traces)
async def list_traces(request: Request, kind: Literal["turn", "run", "job"] | None = None,
                      limit: int = Query(50, ge=1, le=200)) -> Traces:
    found = await store.recent(request.app.state.store.pool, limit=limit, kind=kind)
    return Traces(traces=[Trace(id=s.trace_id, **_step(s)) for s in found])


@router.get("/{of}", response_model=Trace)
async def one_trace(request: Request, of: str) -> Trace:
    """A turn or a run whose end is not on record yet is not found: ask again when it is over."""
    of = of.replace("-", "").lower()
    found = await store.trace(request.app.state.store.pool, of) if re.fullmatch(r"[0-9a-f]{32}", of) else []
    whole = next((s for s in found if s.parent_span_id is None), None)
    if whole is None:
        raise NotFoundError("there is no trace with that id")
    return Trace(id=whole.trace_id, **_step(whole), steps=[Step(**_step(s)) for s in found if s is not whole])
