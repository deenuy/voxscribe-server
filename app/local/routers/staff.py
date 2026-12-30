"""The AI staff board (app/local/staff/): who works for the person, on what, and what needs them. Personal product only.

    GET  /v1/staff/board                      Vox as the chief, every agent, each piece of work that is open, and what closed lately
    GET  /v1/assignments/{id}                 one piece of work, with its timeline and its runs
    POST /v1/assignments/{id}/{action}        pause, resume, cancel, extend or run_now, with the control that the work has anyway.
                                              `actions` of a piece of work says which it can do now. 409 for every other

An approval is given or refused where it always is, POST /v1/approvals/{id}/approve or /decline, with the digest that is shown here.
The event `staff.changed` on GET /v1/events says that the board is another one: there is no stream of its own. With the switch off
(VOXSCRIBE_STAFF_BOARD) these addresses answer 404. Titles and goals are the person's own words: in the answer, and in no log.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field

from app.local.errors import NotFoundError
from app.local.routers._control import may_change, personal_only
from app.local.staff import board, chief


def _switched_on(request: Request) -> None:
    if not chief.on(request.app):
        raise NotFoundError("the staff board is switched off on this engine")


router = APIRouter(prefix="/v1", tags=["staff"], dependencies=[Depends(personal_only), Depends(_switched_on)])

Type = Literal["always_on", "standing", "scheduled", "watch", "mission", "one_off", "system"]
State = Literal["queued", "working", "sleeping", "watching", "needs_you", "retrying", "paused", "completed", "expired", "cancelled", "failed"]
Action = Literal["pause", "resume", "cancel", "extend", "run_now"]
Id = Annotated[str, Path(pattern=r"^[a-z_]{2,20}:[A-Za-z0-9_-]{1,64}$")]


class WaitingApproval(BaseModel):
    id: str
    read_back: str
    args_digest: str
    expires_at: datetime
    side_effect: str                # as in /v1/approvals: what cannot be undone takes a second step there
    confirm: str
    tainted: bool


class StaffOpens(BaseModel):
    screen: str                     # routine, thread, watch, run or brief: where the work is at home in the app
    id: str


class StaffWork(BaseModel):
    id: str
    type: Type
    title: str
    goal: str
    state: State
    state_reason: str               # a code, such as overdue, last_failed, no_source, your_yes, your_choice
    owner_id: str                   # an agent of `staff`, or "vox"
    doing: str                      # what it does now; empty when it does not say
    step: int | None                # null: it counts no steps, and nothing is shown for it
    steps: int | None
    next_at: datetime | None
    wake_on: str
    expires_at: datetime | None
    last_outcome: str | None
    last_at: datetime | None
    created_by: Literal["person", "engine"]
    created_at: datetime | None
    closed_at: datetime | None
    actions: list[Action]           # what it can do now
    trouble: bool
    opens: StaffOpens | None
    approvals: list[WaitingApproval]


class ChiefView(BaseModel):
    id: str
    name: str
    title: str
    health: Literal["on_duty", "degraded", "offline"]       # from the heartbeat
    health_reason: str
    now: str
    summary: str
    since: datetime | None
    assignments: list[StaffWork]


class StaffCounts(BaseModel):
    working: int
    needs_you: int
    active: int = Field(description="Every open piece of work of the person. Neither the chief's own post nor the engine's upkeep is in it.")


class Member(BaseModel):
    id: str
    name: str
    purpose: str
    shape: str
    colour: str
    avatar: str
    state: Literal["available", "on_watch", "needs_you", "working"]
    assignments: list[StaffWork]


class StaffBoard(BaseModel):
    chief: ChiefView
    counts: StaffCounts
    needs_you: list[StaffWork]
    staff: list[Member]
    behind: list[str] = Field(description="The specialists that do the steps of a background run for Vox, by title. They are no agents of the person.")
    system: list[StaffWork]
    recently_closed: list[StaffWork]
    missing: list[str] = Field(description="Kinds of work that could not be read just now.")
    as_of: datetime


class StaffMoment(BaseModel):
    at: datetime
    kind: Literal["state", "started", "ended"]
    state: str
    from_state: str
    note: str
    run: str | None


class WorkRun(BaseModel):
    id: str
    state: str
    started_at: datetime | None
    ended_at: datetime | None
    attempt: int
    outcome: str
    error: str
    note: str


class WorkDetail(BaseModel):
    assignment: StaffWork
    timeline: list[StaffMoment]          # the newest first
    runs: list[WorkRun]


class Longer(BaseModel):
    days: int | None = Field(None, ge=1, le=365, description="Only for extend: from its end on. Neither said: 30.")
    until: datetime | None = None


class StaffDone(BaseModel):
    assignment: StaffWork | None         # null: it is cancelled, and gone from where it was


@router.get("/staff/board", response_model=StaffBoard)
async def staff_board(request: Request) -> dict:
    return board.view(await board.read(request.app))


@router.get("/assignments/{assignment}", response_model=WorkDetail)
async def one_assignment(request: Request, assignment: Id) -> dict:
    return await board.detail(request.app, assignment)


@router.post("/assignments/{assignment}/{action}", response_model=StaffDone, dependencies=[Depends(may_change)])
async def act_on_assignment(request: Request, assignment: Id, action: Action, body: Longer | None = None) -> dict:
    said = body or Longer()
    done = await board.act(request.app, assignment, action, days=said.days, until=said.until)
    chief.changed(request.app)
    return {"assignment": done}
