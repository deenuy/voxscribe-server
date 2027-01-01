"""Background runs (VOX-AGT-001, VOX-AGT-008): ask for one, list them, read a run's journal and
result, cancel one. Personal mode only.

POST stores a queued run; the runner (app/local/agents/port.py) takes it from there. `request` and a
run's result are the person's own data: they are returned to that person and are in no log, event or
journal record. A result is returned only as sentences the response gate decided one by one.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.local.agents import delivery, records
from app.local.agents.port import agent_runner, trace_run
from app.local.agents.store import AgentStore
from app.local.cards import AnyCard
from app.local.errors import ConflictError, EngineError, InvalidRequestError, NotFoundError
from app.local.routers._control import cursor_for, may_change, personal_only, read_cursor
from app.local.turns import run_lines
from app.local.voice.adapters.gate_policy import session_policy

router = APIRouter(prefix="/v1/runs", tags=["runs"], dependencies=[Depends(personal_only)])

MAX_REQUEST_CHARS = 2000

RunState = Literal["queued", "running", "waiting_approval", "paused", "finished", "failed", "cancelled",
                   "delivered"]

_REFUSALS = {
    "runs_disabled": "background work is turned off",
    "queue_full": "three requests are already waiting",
}


class RunCounts(BaseModel):
    modelCalls: int
    toolCalls: int
    handoffs: int
    tokens: int


class Run(BaseModel):
    id: str
    state: RunState
    originKind: Literal["turn", "typed", "schedule"]
    request: str
    currentAgent: str | None
    createdAt: datetime
    startedAt: datetime | None
    finishedAt: datetime | None
    counts: RunCounts
    limitHit: str | None
    errorCode: str | None
    tainted: bool


class RunList(BaseModel):
    runs: list[Run]
    nextCursor: str | None


class RunRequest(BaseModel):
    request: str = Field(min_length=1, max_length=MAX_REQUEST_CHARS)


class JournalEntry(BaseModel):
    seq: int
    kind: str
    agent: str | None
    refKind: str | None
    refId: str | None
    model: str | None
    tokensIn: int | None
    tokensOut: int | None
    durationMs: int | None
    outcome: str | None
    at: datetime


class Journal(BaseModel):
    entries: list[JournalEntry]
    verified: bool              # the chain is whole
    firstBadSeq: int | None     # where it breaks


class ResultSentence(BaseModel):
    text: str
    decision: Literal["pass", "replace"]
    category: str


class RunResult(BaseModel):
    sentences: list[ResultSentence]
    policyVersion: str
    alreadyDelivered: bool      # shown or said before, or being said now: show it, do not say it again
    cards: list[AnyCard]        # the same answer for a screen (app/local/cards.py). Empty when it has none, or no longer


class RunLine(BaseModel):
    sentences: list[ResultSentence]     # to be said as they are. Empty: there is nothing to say now
    policyVersion: str


def _view(run: records.Run) -> Run:
    return Run(id=run.id, state=run.state, originKind=run.origin_kind, request=run.request,
               currentAgent=run.current_agent, createdAt=run.created_at, startedAt=run.started_at,
               finishedAt=run.finished_at, limitHit=run.limit_hit, errorCode=run.error_code, tainted=run.tainted,
               counts=RunCounts(modelCalls=run.model_calls, toolCalls=run.tool_calls, handoffs=run.handoffs,
                                tokens=run.tokens))


def _found(run: records.Run | None) -> records.Run:
    if run is None:
        raise NotFoundError("there is no run with that id")
    return run


@router.get("", response_model=RunList)
async def list_runs(request: Request, state: RunState | None = None, limit: int = Query(50, ge=1, le=100),
                    cursor: str | None = None) -> RunList:
    """Newest first."""
    found = await AgentStore.for_app(request.app).runs(state=state, limit=limit + 1, before=read_cursor(cursor))
    more = len(found) > limit
    found = found[:limit]
    return RunList(runs=[_view(run) for run in found],
                   nextCursor=cursor_for(found[-1].created_at, found[-1].id) if more else None)


@router.post("", response_model=Run, status_code=202, dependencies=[Depends(may_change)])
async def start_run(request: Request, body: RunRequest) -> Run:
    """Queue a run for a typed request. 409 runs_disabled or queue_full stores nothing."""
    if not (text := body.request.strip()):
        raise InvalidRequestError("request: is empty")
    try:
        run = await AgentStore.for_app(request.app).create_run(text, origin_kind="typed")
    except records.NotAllowed as exc:
        raise EngineError(exc.code, _REFUSALS[exc.code], 409) from None
    agent_runner(request.app).notify(run.id)
    return _view(run)


@router.get("/{run_id}", response_model=Run)
async def get_run(request: Request, run_id: str) -> Run:
    return _view(_found(await AgentStore.for_app(request.app).run(run_id)))


@router.get("/{run_id}/journal", response_model=Journal)
async def get_journal(request: Request, run_id: str) -> Journal:
    """What the run did, in order, and whether the chain of digests is whole."""
    store = AgentStore.for_app(request.app)
    run = _found(await store.run(run_id))
    journal = await store.journal(run.id)
    bad = records.first_bad_seq(journal)
    return Journal(verified=bad is None, firstBadSeq=bad, entries=[JournalEntry(
        seq=e.seq, kind=e.step.kind, agent=e.step.agent, refKind=e.step.ref_kind, refId=e.step.ref_id,
        model=e.step.model, tokensIn=e.step.tokens_in, tokensOut=e.step.tokens_out,
        durationMs=e.step.duration_ms, outcome=e.step.outcome, at=e.at) for e in journal])


@router.get("/{run_id}/result", response_model=RunResult)
async def get_result(request: Request, run_id: str) -> RunResult:
    """The run's result as sentences, each decided by the gate. 409 conflict while there is none.
    Asking for it is receiving it: the first answer marks the run delivered."""
    run = _found(await AgentStore.for_app(request.app).run(run_id))
    if run.state in records.OPEN_STATES:
        raise ConflictError("the run has no result yet")
    given = await delivery.result(request.app, run)
    return RunResult(policyVersion=given.policy_version, alreadyDelivered=not given.first, cards=list(given.cards), sentences=[
        ResultSentence(text=x.text, decision=x.decision, category=x.category) for x in given.sentences])


@router.post("/{run_id}/line", response_model=RunLine)
async def run_line(request: Request, run_id: str, late: bool = False) -> RunLine:
    """What the voice client says about a run that its open conversation began: the answer, given once as by GET result, that a change
    waits for a yes, or with `late` that it takes longer. No sentences when the conversation is over or the answer was given before."""
    run = _found(await AgentStore.for_app(request.app).run(run_id))
    said = await run_lines.line(request.app, run, late=late)
    return RunLine(policyVersion=session_policy(request.app).stamp.policy_version, sentences=[
        ResultSentence(text=x.text, decision=x.decision, category=x.category) for x in said])


@router.post("/{run_id}/cancel", response_model=Run, dependencies=[Depends(may_change)])
async def cancel_run(request: Request, run_id: str) -> Run:
    """Cancel an open run and decline what it had waiting. A run already cancelled is returned as it
    is; one that ended otherwise is 409 conflict."""
    store = AgentStore.for_app(request.app)
    try:
        run = _found(await store.move_run(run_id, records.CANCELLED))
    except records.NotAllowed:
        run = _found(await store.run(run_id))
        if run.state != records.CANCELLED:
            raise ConflictError("the run has already ended") from None
        return _view(run)
    trace_run(request.app, run)
    agent_runner(request.app).notify(run.id)
    return _view(run)
