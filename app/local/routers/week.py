"""The days ahead (VOX-ANS-008): the same facts that the voice and the chat tell, for a card on the screen.

    GET /v1/week?range=next_7_days | next_week | this_week     what stands in the calendar and which reminders are due, by day. It only reads
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request

from app.local.errors import ProviderUnavailableError
from app.local.routers._control import personal_only
from app.local.week import board

router = APIRouter(prefix="/v1/week", tags=["week"], dependencies=[Depends(personal_only)])


@router.get("")
async def read(request: Request, range: Literal["next_7_days", "next_week", "this_week"] = "next_7_days") -> dict:      # noqa: A002 - the name in the contract
    """No calendar that can be read is a fault here and never an empty week."""
    found = await board.read(request.app, range)
    if found is None:
        raise ProviderUnavailableError("The calendar can't be read right now.")
    return found
