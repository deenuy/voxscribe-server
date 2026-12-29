"""The receipt under an answer (app/local/memory_store/uses.py): what it used of what is remembered, and what was kept.

    GET /v1/memory/uses?sessionId=    a thread of Ask or a conversation by voice: one entry for each answer that has something

The items come as they are now, so each can be corrected and forgotten with the routes of every remembered item. In a
session of a project that project's own items are among them, and nowhere else.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.local.memory_store import records
from app.local.memory_store.known import confirmed
from app.local.memory_store.uses import Uses
from app.local.routers.ask import in_this_product
from app.local.routers.memory import MemoryItem, _views

router = APIRouter(prefix="/v1/memory", tags=["memory"], dependencies=[Depends(in_this_product)])


class UsedItem(MemoryItem):
    confirmed: bool                 # the person wrote it, said it or said yes to it; false: never say that they told it


class AnswerReceipt(BaseModel):
    answerId: str                   # the run of Ask, or the turn
    used: list[UsedItem]
    kept: list[UsedItem]
    forgotten: int                  # used or kept, and forgotten since


class Receipts(BaseModel):
    answers: list[AnswerReceipt]


@router.get("/uses", response_model=Receipts)
async def receipts(request: Request, sessionId: str = Query(min_length=1, max_length=64)) -> Receipts:
    store = Uses.for_app(request.app)
    found = await store.of_session(sessionId)
    items: dict[str, records.Item] = {i.id: i for receipt in found for i in (*receipt.used, *receipt.kept)}
    views = {i.id: UsedItem(**v.model_dump(), confirmed=confirmed(i)) for v, i in zip(await _views(store, list(items.values())), items.values(), strict=True)}
    return Receipts(answers=[AnswerReceipt(answerId=x.answer, used=[views[i.id] for i in x.used], kept=[views[i.id] for i in x.kept], forgotten=x.forgotten)
                             for x in found])
