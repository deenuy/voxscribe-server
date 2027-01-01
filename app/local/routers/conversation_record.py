"""What a voice client tells for the record (app/local/record/, app/local/health/) beside its turns.

    POST /v1/voice/sessions/{id}/over    {how}       the person ended the conversation there, or nothing more was said
    POST /v1/computers/health            {lines}     how the client's computer and its network did

Neither answers anything that a person waits for. With the record switched off both say that nothing was kept.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.local.health import store as health
from app.local.health.watch import MACBOOK
from app.local.record import kept, recorder

router = APIRouter(prefix="/v1", tags=["voice"])

Percent = Annotated[float, Field(ge=0, le=100)]
Count = Annotated[int, Field(ge=0, le=2**31 - 1)]
Digest = Annotated[str, Field(max_length=40, pattern=r"^[a-z0-9 -]*$")]


class Over(BaseModel):
    how: Literal["user_closed", "timeout"]


class HealthLine(BaseModel):
    """One look at the computer. Digests and numbers: a name of a network, an address or a name of a device has no place here."""

    id: UUID
    sampled_at: datetime
    reason: Literal["sample", "change"]
    changed: list[Literal["link", "kind", "address", "router", "internet", "channel", "access_point", "audio_device"]] = Field(default_factory=list, max_length=8)
    conversation_id: Annotated[str, Field(max_length=64)] | None = None
    mode: Literal["voice", "chat"] | None = None
    cpu_pct: Percent | None = None
    gpu_pct: Percent | None = None
    ram_mb: Count | None = None
    swap_mb: Count | None = None
    audio_device: Digest | None = None
    link_up: bool | None = None
    link_kind: Literal["wifi", "cable", "other"] | None = None
    signal_dbm: Annotated[int, Field(ge=-200, le=50)] | None = None
    channel: Annotated[int, Field(ge=0, le=1000)] | None = None
    address_hash: Digest | None = None
    access_point: Digest | None = None
    router_ok: bool | None = None
    internet_ok: bool | None = None
    peer_rtt_ms: Annotated[float, Field(ge=0, le=600_000)] | None = None


class HealthLines(BaseModel):
    lines: list[HealthLine] = Field(max_length=500)


class Kept(BaseModel):
    kept: bool


@router.post("/voice/sessions/{session_id}/over", response_model=Kept)
async def conversation_over(request: Request, session_id: UUID, body: Over):
    """The record of the conversation gets its end. The engine alone would only see that nothing more comes, and call it a timeout."""
    recorder(request.app).closed_by_person(str(session_id), body.how)
    return Kept(kept=kept(request.app))


@router.post("/computers/health", response_model=Kept)
async def computer_health(request: Request, body: HealthLines):
    """Lines that the client's computer wrote down first. The same line sent twice is there once."""
    if kept(request.app) and body.lines:
        await health.keep(request.app.state.store.pool, [line.model_dump() | {"id": str(line.id), "machine": MACBOOK} for line in body.lines])
    return Kept(kept=kept(request.app))
