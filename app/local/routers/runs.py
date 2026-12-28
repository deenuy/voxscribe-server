"""Background runs (VOX-AGT-001, VOX-AGT-008): ask for one, list them, read a run's journal and
result, cancel one. Personal mode only.

POST stores a queued run; the runner (app/local/agents/port.py) takes it from there. `request` and a
run's result are the person's own data: they are returned to that person and are in no log, event or
journal record. A result is returned only as sentences the response gate decided one by one.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from voxscribe.session.ports import GATE_PASS

from app.local.agents import records
from app.local.agents.port import agent_runner
from app.local.agents.store import AgentStore
from app.local.errors import ConflictError, EngineError, InvalidRequestError, NotFoundError
from app.local.reply_chain import split_sentences
from app.local.routers._control import cursor_for, may_change, personal_only, read_cursor
from app.local.voice.adapters.gate_policy import CorePolicyGate, TurnGate, session_policy

router = APIRouter(prefix="/v1/runs", tags=["runs"], dependencies=[Depends(personal_only)])
log = logging.getLogger("app.local.routers.runs")

MAX_REQUEST_CHARS = 2000

RunState = Literal["queued", "running", "waiting_approval", "paused", "finished", "failed", "cancelled",
                   "delivered"]

_REFUSALS = {
    "runs_disabled": "background work is turned off",
    "queue_full": "three requests are already waiting",
}

# What is said for a run with no result to give. Scripted, and gated like any other sentence.
_ENDED_LINES = {records.FAILED: "I couldn't finish that.", records.CANCELLED: "That was cancelled."}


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
    """The run's result as sentences, each decided by the gate. 409 conflict while there is none."""
    store = AgentStore.for_app(request.app)
    run = _found(await store.run(run_id))
    if run.state in records.OPEN_STATES:
        raise ConflictError("the run has no result yet")
    text = _ENDED_LINES.get(run.state) or run.result or _ENDED_LINES[records.FAILED]
    return _gated(request.app, text, await store.write_receipts(run.id))


def _gated(app, text: str, receipts: list[str]) -> RunResult:
    """Every sentence through the gate a spoken turn uses. One it refuses is replaced by the gate's
    own line; a gate that fails replaces everything with the policy's fail-closed line."""
    inner = CorePolicyGate(session_policy(app))
    gate = TurnGate(inner)
    sentences: list[ResultSentence] = []
    try:
        for sentence in split_sentences(text):
            verdict = gate.check(sentence, receipts)
            if verdict.decision == GATE_PASS:
                sentences.append(ResultSentence(text=sentence, decision="pass", category="ok"))
            else:
                sentences.append(ResultSentence(text=verdict.replacement or inner.fail_closed_phrase,
                                                decision="replace", category=verdict.category))
    except Exception as exc:  # noqa: BLE001 - fail closed: what a model wrote is not returned
        log.error("run result: the gate failed, fail-closed line used error=%s", type(exc).__name__)
        line, _, category = gate.fallback(inner.fail_closed_phrase)
        sentences = [ResultSentence(text=line, decision="replace", category=category or "gate_error")] if line else []
    return RunResult(sentences=sentences, policyVersion=inner.policy_version)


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
    agent_runner(request.app).notify(run.id)
    return _view(run)
