"""What the person promised and what they wait for (VOX-AGT-015). Personal mode only."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from app.local.chief_of_staff import commitments as c
from app.local.chief_of_staff.brief import now_and_zone
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.routers._control import may_change, personal_only

router = APIRouter(prefix="/v1/commitments", tags=["commitments"], dependencies=[Depends(personal_only)])

Direction = Literal["i_owe", "owed_to_me"]
What = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=c.MAX_WHAT,
                                        pattern=r"^[^\r\n]+$")]
Who = Annotated[str, StringConstraints(strip_whitespace=True, max_length=c.MAX_PERSON, pattern=r"^[^\r\n]*$")]
CLOSED_SHOWN = timedelta(days=7)


class CommitmentView(BaseModel):
    id: str
    direction: Direction
    what: str
    person: str | None
    dueOn: date | None
    state: Literal["suggested", "open", "waiting", "done", "dropped"]
    sourceKind: Literal["turn", "typed", "recording", "mail", "calendar"]
    sourceRef: str | None
    daysLate: int                   # 0 when it is not late
    createdAt: datetime
    closedAt: datetime | None
    closedBy: Literal["person", "evidence"] | None


class CommitmentList(BaseModel):
    commitments: list[CommitmentView]       # what is due first; what was closed in the last week, last


class NewCommitment(BaseModel):
    direction: Direction
    what: What
    person: Who | None = None
    dueOn: date | None = None


class CommitmentChange(BaseModel):
    direction: Direction | None = None
    what: What | None = None
    person: Who | None = None               # null or empty takes the name away
    dueOn: date | None = None               # null takes the day away
    # open or waiting accepts a suggestion, or opens a closed one again
    state: Literal["open", "waiting", "done", "dropped"] | None = Field(default=None)


def _view(app, x: c.Commitment) -> CommitmentView:
    now, tz = now_and_zone(app)
    return CommitmentView(
        id=x.id, direction=x.direction, what=x.what, person=x.person, dueOn=x.due_on, state=x.state,
        sourceKind=x.source_kind, sourceRef=x.source_ref, daysLate=max(0, x.days_late(now.astimezone(tz).date())),
        createdAt=x.created_at, closedAt=x.closed_at, closedBy=x.closed_by)


@router.get("", response_model=CommitmentList)
async def list_commitments(request: Request) -> CommitmentList:
    """Suggestions, what is open or waiting, and what was closed in the last seven days. A refused
    suggestion is not listed."""
    app, store = request.app, c.Commitments.for_app(request.app)
    await store.refresh()
    current = await store.in_state(c.SUGGESTED, *c.ACTIVE)
    closed = [x for x in await store.closed_since(now_and_zone(app)[0] - CLOSED_SHOWN) if x.state == c.DONE]
    return CommitmentList(commitments=[_view(app, x) for x in (*current, *closed)])


@router.post("", response_model=CommitmentView, status_code=201, dependencies=[Depends(may_change)])
async def add_commitment(request: Request, body: NewCommitment) -> CommitmentView:
    """Write one down. The same words for the same person are the one that is there."""
    kept = await c.Commitments.for_app(request.app).note(
        direction=body.direction, what=body.what, person=body.person or None, due_on=body.dueOn, source_kind=c.TYPED)
    return _view(request.app, kept)


@router.patch("/{commitment_id}", response_model=CommitmentView, dependencies=[Depends(may_change)])
async def change_commitment(request: Request, commitment_id: str, body: CommitmentChange) -> CommitmentView:
    """Change, accept, close or drop one. Only the fields that are sent change."""
    sent = body.model_fields_set
    if any(getattr(body, name) is None for name in sent & {"direction", "what", "state"}):
        raise InvalidRequestError("direction, what and state cannot be null")
    values = {column: getattr(body, name) for name, column in (
        ("direction", "direction"), ("what", "what"), ("person", "person"), ("dueOn", "due_on"), ("state", "state"))
        if name in sent}
    if "person" in values:
        values["person"] = values["person"] or None
    try:
        changed = await c.Commitments.for_app(request.app).change(commitment_id, **values)
    except c.Duplicate:
        raise ConflictError("another commitment says the same") from None
    if changed is None:
        raise NotFoundError("there is no commitment with that id")
    return _view(request.app, changed)
