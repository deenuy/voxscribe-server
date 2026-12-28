"""Approvals (VOX-AGT-006): the proposals that wait for a person's yes, and the yes or no itself.

A yes names the digest of the arguments the person was shown. It is refused when that digest is not
the proposal's, when the proposal was already decided, when its time has passed, and when the tool
changed or was withdrawn since. Personal mode only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.local.agents import records
from app.local.agents.port import agent_runner
from app.local.agents.roles import agent_roles
from app.local.agents.store import AgentStore
from app.local.errors import EngineError, NotFoundError
from app.local.routers._control import may_change, personal_only
from app.local.tools.registry import tool_registry

router = APIRouter(prefix="/v1/approvals", tags=["approvals"], dependencies=[Depends(personal_only)])

ApprovalState = Literal["waiting", "approved", "declined", "expired", "executed", "void"]

_REFUSALS = {
    records.MISMATCH_CODE: "this is not what the approval was asked for",
    records.USED_CODE: "this has already been decided",
    records.EXPIRED_CODE: "the time to approve this has passed",
    records.VOID_CODE: "the tool has changed or was withdrawn since this was proposed",
}


class Approval(BaseModel):
    id: str
    runId: str
    agent: str
    tool: str
    sideEffect: str
    confirm: str
    readBack: str
    argsDigest: str
    reviewerVerdict: str
    reviewerNote: str | None
    tainted: bool
    state: ApprovalState
    createdAt: datetime
    expiresAt: datetime


class ApprovalList(BaseModel):
    approvals: list[Approval]


class ApproveRequest(BaseModel):
    argsDigest: str = Field(min_length=1, max_length=128)


def _view(p: records.Proposal) -> Approval:
    return Approval(id=p.id, runId=p.run_id, agent=p.agent, tool=p.tool, sideEffect=p.side_effect,
                    confirm=p.confirm, readBack=p.read_back, argsDigest=p.args_digest,
                    reviewerVerdict=p.reviewer_verdict, reviewerNote=p.reviewer_note, tainted=p.tainted,
                    state=p.state, createdAt=p.created_at, expiresAt=p.expires_at)


async def _expire(app, store: AgentStore) -> None:
    for run_id in await store.expire_proposals():
        agent_runner(app).notify(run_id)


@router.get("", response_model=ApprovalList)
async def list_approvals(request: Request, state: ApprovalState | None = None) -> ApprovalList:
    """Newest first. What has passed its time is closed before the list is read."""
    store = AgentStore.for_app(request.app)
    await _expire(request.app, store)
    return ApprovalList(approvals=[_view(p) for p in await store.proposals(state=state)])


async def _decided(request: Request, decision) -> Approval:
    """Run one decision; a refusal is a 409 that names the reason."""
    try:
        proposal = await decision
    except records.NotAllowed as exc:
        if exc.code in (records.EXPIRED_CODE, records.VOID_CODE):
            agent_runner(request.app).notify(None)      # it may have closed just now; a run waits on it
        raise EngineError(exc.code, _REFUSALS[exc.code], 409) from None
    if proposal is None:
        raise NotFoundError("there is no approval with that id")
    agent_runner(request.app).notify(proposal.run_id)
    return _view(proposal)


@router.post("/{approval_id}/approve", response_model=Approval, dependencies=[Depends(may_change)])
async def approve(request: Request, approval_id: str, body: ApproveRequest) -> Approval:
    app = request.app

    def version_in_force(proposal: records.Proposal) -> str | None:
        role, spec = agent_roles(app).get(proposal.agent), tool_registry(app).get(proposal.tool)
        return spec.version if role is not None and spec is not None and role.may_use(spec.name) else None

    return await _decided(request, AgentStore.for_app(app).approve(
        approval_id, args_digest=body.argsDigest, tool_version=version_in_force))


@router.post("/{approval_id}/decline", response_model=Approval, dependencies=[Depends(may_change)])
async def decline(request: Request, approval_id: str) -> Approval:
    return await _decided(request, AgentStore.for_app(request.app).decline(approval_id))
