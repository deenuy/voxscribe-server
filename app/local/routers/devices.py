"""The person's own Mac, doing for the engine what only it can (VOX-TLS-029, app/local/devices/link.py).

    POST   /v1/devices/link        "here is what I can do and what I found; is there anything for me?" It waits up to
                                   25 seconds for something, and is asked again at once
    DELETE /v1/devices/link/{id}   the app is closing

Personal mode only. The answers are the person's own entries, on their way to a tool; nothing of them is logged.
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local.devices.link import links_of
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/devices", tags=["devices"], dependencies=[Depends(personal_only), Depends(may_change)])

Code = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,40}$")]


class DeviceAnswer(BaseModel):
    id: str = Field(max_length=64)
    ok: bool
    result: Any = None
    code: Code | None = None


class DeviceQuestion(BaseModel):
    deviceId: str = Field(min_length=8, max_length=64)
    name: str = Field(min_length=1, max_length=60)          # "MacBook Pro", never the person's name for it
    offers: dict[Code, Code] = Field(max_length=8)          # service -> its state: ready, not_installed, off ...
    answers: list[DeviceAnswer] = Field(default_factory=list, max_length=16)


class DeviceRequest(BaseModel):
    id: str
    service: str
    op: str
    args: dict[str, Any]


class DeviceRequests(BaseModel):
    requests: list[DeviceRequest]


@router.post("/link", response_model=DeviceRequests)
async def link(request: Request, body: DeviceQuestion) -> DeviceRequests:
    found = await links_of(request.app).poll(body.deviceId, body.name, body.offers, [a.model_dump() for a in body.answers])
    return DeviceRequests(requests=[DeviceRequest(**r) for r in found])


@router.delete("/link/{device_id}", status_code=204)
async def leave(request: Request, device_id: str) -> Response:
    links_of(request.app).leave(device_id)
    return Response(status_code=204)
