"""The Quality page's Conversations (VOX-OBS-011), ported from the owner's other project and adapted to the engine.

    GET /v1/quality/conversations    one page of conversations, newest first; `show` chooses (all, look, down); `run` opens the
                                     conversation of one question

Each conversation is one row with totals. Its answers, each question with its own measures, its thumb, its tokens and the
identifier of its trace, come with it. The totals add up the answers and never average them, so one bad answer is not hidden
by a long good one. A measure that did not apply is null, which is not zero.

Personal product only, and off until VOXSCRIBE_QUALITY_DASHBOARD is set: while off the answer says so and lists nothing.
The question's own text is returned, as the owner's page shows it. The answer, an unsupported statement and the comment of a
thumb are never returned, and no part of this is logged or put in a trace.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from app.local.quality import store
from app.local.routers._control import PERSONAL
from app.local.tools.network import product_mode

router = APIRouter(prefix="/v1/quality", tags=["quality"])

Show = Literal["all", "look", "down"]


class Answer(BaseModel):
    id: str
    question: str                   # the person's own words, as the owner's page shows them; never the answer
    at: datetime
    ms: int | None                  # the time to the answer; null: none recorded
    kind: str | None                # the kind chosen by rule: goal, research, draft, routine or lookup
    routine: bool
    tokensIn: int | None            # null: no model call of this question was recorded
    tokensOut: int | None
    calls: int                      # model calls recorded for it
    callsFailed: int
    estimated: bool                 # some of its tokens were counted from the length of a text
    claims: int | None              # statements the support check looked at; null: not checked
    supported: int | None           # of those, backed by the passage they cite
    failure: str                    # none, unsupported, not_finished, not_checked, stopped or running
    vote: int                       # 1 thumb up, -1 thumb down, 0 none
    reasons: list[str]              # reasons chosen from the fixed list
    memory: bool                    # something the person keeps was used in the answer
    traceId: str                    # the question's trace, for its steps (GET /v1/traces/{traceId})
    traceStatus: str | None         # how that trace ended; null: not kept
    unanswered: bool
    finished: bool


class Conversation(BaseModel):
    id: str                         # the thread of Ask, which opens it in Ask
    answers: int
    tokensIn: int | None
    tokensOut: int | None
    estimated: bool
    claims: int
    supported: int
    slowest: int | None
    up: int
    down: int
    failures: list[str]
    list: list[Answer]


class Conversations(BaseModel):
    state: Literal["on", "off"]
    total: int
    page: int
    conversations: list[Conversation]


def _on(request: Request) -> bool:
    return bool(getattr(request.app.state.settings, "quality_dashboard", False)) and product_mode(request.app) == PERSONAL


def _count(value) -> int | None:
    return None if value is None else int(value)


@router.get("/conversations", response_model=Conversations)
async def conversations(request: Request, show: Show = "all", offset: int = Query(0, ge=0, le=100_000),
                        run: uuid.UUID | None = None) -> Conversations:
    if not _on(request):
        return Conversations(state="off", total=0, page=store.PAGE, conversations=[])
    async with request.app.state.store.pool.connection() as conn:
        total, rows = await store.page(conn, show=show, offset=offset, run=run)
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        grouped.setdefault(r["conversation"], []).append(r)
    return Conversations(state="on", total=total, page=store.PAGE,
                         conversations=[_conversation(cid, found) for cid, found in grouped.items()])


def _answer(r: dict) -> Answer:
    calls = int(r["calls"])
    return Answer(
        id=r["id"], question=r["question"], at=r["at"], ms=_count(r["ms"]), kind=r["kind"], routine=bool(r["routine"]),
        tokensIn=_count(r["tokens_in"]) if calls else None, tokensOut=_count(r["tokens_out"]) if calls else None, calls=calls,
        callsFailed=int(r["calls_failed"]), estimated=bool(r["estimated"]), claims=_count(r["claims"]), supported=_count(r["supported"]),
        failure=r["failure"], vote=int(r["vote"]), reasons=list(r["reasons"] or []), memory=bool(r["memory"]), traceId=r["trace"],
        traceStatus=r["trace_status"], unanswered=bool(r["unanswered"]), finished=bool(r["finished"]))


def _conversation(cid: str, found: list[dict]) -> Conversation:
    """The row: its answers added up. Statements are summed, never averaged; the slowest is the largest time there is."""
    answers = [_answer(r) for r in found]
    measured = [a for a in answers if a.calls]
    return Conversation(
        id=cid, answers=len(answers),
        tokensIn=sum(a.tokensIn for a in measured) if measured else None,
        tokensOut=sum(a.tokensOut for a in measured) if measured else None,
        estimated=any(a.estimated for a in answers),
        claims=sum(a.claims or 0 for a in answers), supported=sum(a.supported or 0 for a in answers),
        slowest=max((a.ms for a in answers if a.ms is not None), default=None),
        up=sum(1 for a in answers if a.vote > 0), down=sum(1 for a in answers if a.vote < 0),
        failures=sorted({a.failure for a in answers if a.failure != "none"}), list=answers)
