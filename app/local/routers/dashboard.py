"""The monitoring dashboard (VOX-CTL-004). Every figure is a count over stored rows
(app/local/agents/records.py says what each one counts); only `health` is asked at the moment of the
request. Names, counts, durations and codes: no word of a request, a prompt or a result.

In a product without agents the list of agents is empty and the totals count the tool calls of turns.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.local import backups
from app.local import runtime_status as rt
from app.local.agents.records import Figures
from app.local.agents.roles import agent_roles
from app.local.agents.store import AgentStore
from app.local.connectors import executor as connectors
from app.local.routers._control import has_agents
from app.local.routers.traces import ViewerState, viewer_state
from app.local.tools import web_search
from app.local.tools.network import network_decision

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])

Period = Literal["24h", "7d", "30d"]
_PERIODS = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30)}


class Totals(BaseModel):
    runsByState: dict[str, int]
    toolCallsByStatus: dict[str, int]
    failures: int
    p50Ms: int | None
    p95Ms: int | None


class AgentFigures(Totals):
    name: str


class ConnectorHealth(BaseModel):
    name: str
    state: Literal["ok", "degraded", "off"]
    reason: str                                 # a code


class MissingModel(BaseModel):
    role: Literal["reply", "main", "live-assist", "embedding"]
    model: str


class BackupHealth(BaseModel):
    # ok: a good backup is at most 48 hours old. late: it is older, or there was none. off: not set up here.
    state: Literal["ok", "late", "off"]
    lastGoodAt: datetime | None                 # restored and compared
    lastCopyAt: datetime | None                 # on a second machine


class Health(BaseModel):
    engine: Literal["ok"]                       # it answered
    # ok: every configured model is installed. degraded: one is missing, and missingModels names it.
    # unavailable: the local model server does not answer.
    models: Literal["ok", "degraded", "unavailable"]
    missingModels: list[MissingModel]
    search: Literal["ok", "unavailable", "off"]
    connectors: list[ConnectorHealth]
    traceViewer: ViewerState
    backup: BackupHealth


class DashboardView(BaseModel):
    period: Period
    agents: list[AgentFigures]
    totals: Totals
    waitingApprovals: int
    activeRunId: str | None
    health: Health


def _figures(f: Figures) -> dict:
    return {"runsByState": f.runs_by_state, "toolCallsByStatus": f.tool_calls_by_status, "failures": f.failures,
            "p50Ms": f.p50_ms, "p95Ms": f.p95_ms}


async def _health(app) -> Health:
    settings = app.state.settings
    decision = await network_decision(app)

    async def missing() -> list[tuple[str, str]] | None:
        if settings.providers == "fake":
            return []
        return rt.missing_models(settings, await rt.probe_runtime(settings.ollama_host))

    async def search() -> str:
        if not decision.allowed:
            return "off"
        return "ok" if await web_search.is_reachable() else "unavailable"

    absent, search_state, connected, viewer = await asyncio.gather(
        missing(), search(), connectors.health(app), viewer_state(app))
    kept = await asyncio.to_thread(backups.status, settings.backups_dir)
    return Health(engine="ok", models="unavailable" if absent is None else "degraded" if absent else "ok",
                  missingModels=[MissingModel(role=role, model=tag) for role, tag in absent or ()],
                  search=search_state, connectors=connected, traceViewer=viewer,
                  backup=BackupHealth(state=kept.state, lastGoodAt=kept.last_good_at, lastCopyAt=kept.last_copy_at))


@router.get("", response_model=DashboardView)
async def get_dashboard(request: Request, period: Period = "24h") -> DashboardView:
    app = request.app
    board = await AgentStore.for_app(app).dashboard(_PERIODS[period])
    names = list(agent_roles(app)) if has_agents(app) else []
    return DashboardView(
        period=period, agents=[AgentFigures(name=name, **_figures(board.agents[name])) for name in names],
        totals=Totals(**_figures(board.totals)), waitingApprovals=board.waiting_approvals,
        activeRunId=board.active_run_id, health=await _health(app))
