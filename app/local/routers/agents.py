"""The agent roster (VOX-CTL-003, VOX-AGT-002): the fixed roles, their state, and the tools each may
use. The owner pauses, resumes and stops a role and withdraws a tool here.

State and figures are the stored ones. `enabled` is the tenant's switch; `available` says whether
this engine can execute runs at all, with the reason when it cannot. Personal mode only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.local.agents import readiness, records
from app.local.agents.port import agent_runner
from app.local.agents.roles import COORDINATOR, Role, agent_roles
from app.local.agents.store import AgentStore
from app.local.connectors import executor as connectors
from app.local.errors import NotFoundError
from app.local.routers._control import may_change, personal_only
from app.local.tools.registry import tool_registry

router = APIRouter(prefix="/v1/agents", tags=["agents"], dependencies=[Depends(personal_only)])

AgentState = Literal["running", "paused", "stopped"]


class AgentTool(BaseModel):
    name: str
    summary: str
    offered: bool       # the mode, the network decision and its connector allow it now
    blocked: bool       # the owner withdrew it from this agent


class AgentCounts(BaseModel):
    runs: int
    toolCalls: int
    failures: int


class Agent(BaseModel):
    name: str
    title: str
    purpose: str
    state: AgentState
    model: str
    currentRunId: str | None
    lastActiveAt: datetime | None
    handsTo: list[str]
    tools: list[AgentTool]
    counts: AgentCounts


class StoppedAgent(Agent):
    unfinished: list[str]       # the runs that ended because the agent was stopped


class AgentRoster(BaseModel):
    enabled: bool
    available: bool
    unavailableReason: str | None
    agents: list[Agent]


class RunsSwitch(BaseModel):
    enabled: bool


class ToolSwitch(BaseModel):
    blocked: bool


async def _agents(request: Request, roles: list[Role]) -> list[Agent]:
    app = request.app
    store = AgentStore.for_app(app)
    states, blocks = await store.agent_states(), await store.tool_blocks()
    activity = await store.activity()
    allowed = {spec.name for spec in await connectors.offered(app)}
    specs = tool_registry(app).specs()
    return [Agent(
        name=role.name, title=role.title, purpose=role.purpose,
        state=states.get(role.name, records.AGENT_RUNNING),
        model=str(getattr(app.state.settings, role.model)),
        currentRunId=activity[role.name].current_run_id, lastActiveAt=activity[role.name].last_active_at,
        handsTo=list(role.hands_to),
        tools=[AgentTool(name=s.name, summary=s.summary, offered=s.name in allowed,
                         blocked=(role.name, s.name) in blocks) for s in specs if role.may_use(s.name)],
        counts=AgentCounts(runs=activity[role.name].runs, toolCalls=activity[role.name].tool_calls,
                           failures=activity[role.name].failures),
    ) for role in roles]


def _role(request: Request, name: str) -> Role:
    role = agent_roles(request.app).get(name)
    if role is None:
        raise NotFoundError("there is no agent with that name")
    return role


@router.get("", response_model=AgentRoster)
async def list_agents(request: Request) -> AgentRoster:
    reason = agent_runner(request.app).unavailable_reason or await readiness.problem(request.app)
    return AgentRoster(enabled=await AgentStore.for_app(request.app).enabled(), available=reason is None,
                       unavailableReason=reason,
                       agents=await _agents(request, list(agent_roles(request.app).values())))


@router.put("/enabled", response_model=RunsSwitch, dependencies=[Depends(may_change)])
async def switch_runs(request: Request, body: RunsSwitch) -> RunsSwitch:
    """Turn background runs on or off for this tenant. Off starts no queued run and takes no new one."""
    await AgentStore.for_app(request.app).set_enabled(body.enabled)
    agent_runner(request.app).notify(None)
    return body


async def _set_state(request: Request, name: str, state: str, *, stop: bool = False) -> tuple[Agent, list[str]]:
    role = _role(request, name)
    ended = await AgentStore.for_app(request.app).set_agent_state(
        name, state,
        # Every open run is the coordinator's; another role's are those it has in hand.
        ends=(lambda run: name in (COORDINATOR, run.current_agent)) if stop else None)
    agent_runner(request.app).notify(None)
    return (await _agents(request, [role]))[0], ended


@router.post("/{name}/pause", response_model=Agent, dependencies=[Depends(may_change)])
async def pause_agent(request: Request, name: str) -> Agent:
    """The agent starts no new step and keeps its work."""
    return (await _set_state(request, name, records.AGENT_PAUSED))[0]


@router.post("/{name}/resume", response_model=Agent, dependencies=[Depends(may_change)])
async def resume_agent(request: Request, name: str) -> Agent:
    return (await _set_state(request, name, records.AGENT_RUNNING))[0]


@router.post("/{name}/stop", response_model=StoppedAgent, dependencies=[Depends(may_change)])
async def stop_agent(request: Request, name: str) -> StoppedAgent:
    """The agent's open runs are cancelled and named in `unfinished`."""
    agent, ended = await _set_state(request, name, records.AGENT_STOPPED, stop=True)
    return StoppedAgent(**agent.model_dump(), unfinished=ended)


@router.put("/{name}/tools/{tool}", response_model=Agent, dependencies=[Depends(may_change)])
async def switch_tool(request: Request, name: str, tool: str, body: ToolSwitch) -> Agent:
    """Withdraw a tool from an agent, or give it back. Its unused approvals for that tool are void."""
    role = _role(request, name)
    if tool_registry(request.app).get(tool) is None or not role.may_use(tool):
        raise NotFoundError("this agent has no tool with that name")
    await AgentStore.for_app(request.app).set_tool_blocked(name, tool, body.blocked)
    agent_runner(request.app).notify(None)
    return (await _agents(request, [role]))[0]
