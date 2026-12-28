"""What the assistant used its AI for (docs/usage.md): tokens, time and money, and the person's own limits.

    GET /v1/usage           the figures of a period, against the period before
    GET /v1/usage/calls     the newest calls, one by one
    GET /v1/usage/limits    the limits and how far each is used; PUT replaces them all
    GET /v1/usage/export    the calls, or the sums of each day, as CSV

Counts, codes, names of models and times: never a word of what was asked or answered.
"""
from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from app.local import tenancy
from app.local.context import device_zone
from app.local.errors import EngineError, InvalidRequestError
from app.local.routers._control import cursor_for, may_change, read_cursor
from app.local.usage import limits as rules
from app.local.usage import report, store
from app.local.usage.features import FEATURES
from app.local.usage.ledger import Ledger, NoLedger, ledger

router = APIRouter(prefix="/v1/usage", tags=["usage"])

Status = Literal["ok", "failed", "stopped", "refused"]
_MOST = 2**53 - 1                   # the largest whole number a browser reads exactly


class Figures(BaseModel):
    calls: int                      # without the refused ones, which never reached a model
    failed: int
    stopped: int                    # given up by the engine, for example because the person began to speak
    refused: int                    # by the person's own limit
    tokensIn: int
    tokensOut: int
    tokensCached: int               # of tokensIn, where the provider says so
    estimatedShare: float           # 0 to 1: how much of the tokens was worked out from the length of the text
    modelSeconds: float
    ownMachineSeconds: float
    typicalMs: int | None
    slowMs: int | None              # 1 call in 20 takes this long or longer
    costMicros: int | None          # millionths of the currency; null: no price is known, which is not 0
    currency: str
    unpricedCalls: int              # calls that costMicros leaves out


class Change(BaseModel):
    """In percent, against the period before; null when there is nothing to compare with."""

    tokens: float | None
    calls: float | None
    modelSeconds: float | None
    cost: float | None


class DayFigures(Figures):
    day: date


class FeatureFigures(Figures):
    feature: str
    label: str


class ProviderFigures(Figures):
    provider: str
    ownMachine: bool


class ModelFigures(ProviderFigures):
    model: str
    kind: str


class Failure(BaseModel):
    code: str
    calls: int


class LimitView(BaseModel):
    feature: str | None             # null: everything
    label: str
    period: rules.Period
    measure: rules.Measure
    amount: int                     # tokens, or millionths of the currency
    currency: str | None
    onReach: rules.OnReach
    used: int
    share: float                    # used of amount; 1 or more is past the limit
    state: Literal["ok", "near", "over"]
    until: datetime                 # when it starts again from nothing


class FeatureName(BaseModel):
    feature: str
    label: str


class Usage(BaseModel):
    state: Literal["on", "off"]     # off: this product keeps no record of its calls
    period: report.Period
    timeZone: str                   # the person's: their days are cut in it
    from_: datetime = Field(alias="from")
    to: datetime
    comparedFrom: datetime
    comparedTo: datetime
    totals: Figures
    before: Figures
    change: Change
    byDay: list[DayFigures]
    byFeature: list[FeatureFigures]
    byModel: list[ModelFigures]
    byProvider: list[ProviderFigures]
    failures: list[Failure]
    limits: list[LimitView]
    dropped: int                    # calls that could not be recorded since the engine started


class CallView(BaseModel):
    id: str
    at: datetime
    feature: str
    label: str
    provider: str
    model: str
    kind: str
    ownMachine: bool
    tokensIn: int
    tokensOut: int
    tokensCached: int | None
    estimated: bool
    durationMs: int
    status: Status
    errorCode: str | None
    costMicros: int | None
    currency: str | None
    rateVersion: str | None
    traceId: str | None
    turnId: str | None
    runId: str | None


class Calls(BaseModel):
    calls: list[CallView]
    nextCursor: str | None


class LimitWanted(BaseModel):
    feature: str | None = None
    period: rules.Period
    measure: rules.Measure
    amount: int = Field(ge=1, le=_MOST)
    onReach: rules.OnReach = "warn"

    @model_validator(mode="after")
    def _known(self) -> LimitWanted:
        if self.feature is not None and self.feature not in FEATURES:
            raise ValueError("feature: is not one the engine knows")
        return self


class LimitsWanted(BaseModel):
    limits: list[LimitWanted] = Field(max_length=50)


class Limits(BaseModel):
    currency: str                   # what an amount of money is in
    limits: list[LimitView]
    features: list[FeatureName]     # what a limit can be for


def _limit(s: rules.Standing) -> LimitView:
    return LimitView(feature=s.limit.feature, label=FEATURES.get(s.limit.feature, "Everything") if s.limit.feature else "Everything",
                     period=s.limit.period, measure=s.limit.measure, amount=s.limit.amount, currency=s.limit.currency,
                     onReach=s.limit.on_reach, used=s.used, share=round(s.used / s.limit.amount, 4), state=s.state, until=s.until)


@router.get("", response_model=Usage)
async def usage(request: Request, period: report.Period = "7d") -> Usage:
    kept = await _up_to_date(request)
    async with request.app.state.store.pool.connection() as conn:
        zone, at = await _zone(request, conn), _now(request)
        figures = await report.read(conn, period=period, at=at, zone=zone, currency=kept.card.currency)
        stands = await rules.standing(conn, zone, at)
    return Usage(state="on" if isinstance(kept, Ledger) else "off", period=period, timeZone=zone,
                 limits=[_limit(s) for s in stands], dropped=kept.dropped, **figures)


@router.get("/calls", response_model=Calls)
async def calls(request: Request, limit: int = Query(50, ge=1, le=200), cursor: str | None = None,
                feature: str | None = Query(None, max_length=40), status: Status | None = None) -> Calls:
    """The newest first. `nextCursor` gives the ones before these; null when there are none."""
    async with request.app.state.store.pool.connection() as conn:
        rows = await store.newest(conn, limit=limit + 1, before=read_cursor(cursor), feature=feature, status=status)
    more, rows = len(rows) > limit, rows[:limit]
    return Calls(nextCursor=cursor_for(rows[-1].at, rows[-1].id) if more else None, calls=[CallView(
        id=r.id, at=r.at, feature=r.feature, label=FEATURES.get(r.feature, FEATURES["other"]), provider=r.provider, model=r.model,
        kind=r.kind, ownMachine=r.own_machine, tokensIn=r.tokens_in, tokensOut=r.tokens_out, tokensCached=r.tokens_cached,
        estimated=r.estimated, durationMs=r.duration_ms, status=r.status, errorCode=r.error_code, costMicros=r.cost_micros,
        currency=r.currency, rateVersion=r.rate_version, traceId=r.trace_id, turnId=r.turn_id,
        runId=str(r.run_id) if r.run_id else None) for r in rows])


async def _limits(request: Request) -> Limits:
    kept = await _up_to_date(request)
    async with request.app.state.store.pool.connection() as conn:
        stands = await rules.standing(conn, await _zone(request, conn), _now(request))
    return Limits(currency=kept.card.currency, limits=[_limit(s) for s in stands],
                  features=[FeatureName(feature=name, label=label) for name, label in FEATURES.items()])


@router.get("/limits", response_model=Limits)
async def get_limits(request: Request) -> Limits:
    return await _limits(request)


@router.put("/limits", response_model=Limits, dependencies=[Depends(may_change)])
async def put_limits(request: Request, body: LimitsWanted) -> Limits:
    """These limits and no others; an empty list removes them all. "stop" holds back models outside the owner's own
    machine only: for a model on it a limit always just warns."""
    kept = ledger(request.app)
    if not isinstance(kept, Ledger):
        raise EngineError("mode_not_allowed", "this product keeps no record of its calls, so it could not keep a limit", 403)
    if len({(w.feature, w.period, w.measure) for w in body.limits}) != len(body.limits):
        raise InvalidRequestError("limits: two are for the same thing, the same time and the same measure")
    async with request.app.state.store.pool.connection() as conn:
        await store.set_limits(conn, tenancy.current_tenant(), [
            (w.feature, w.period, w.measure, w.amount, kept.card.currency if w.measure == "money" else None, w.onReach)
            for w in body.limits])
    kept.forget_answers()
    return await _limits(request)


@router.get("/export", response_class=StreamingResponse, responses={200: {"content": {"text/csv": {}}}})
async def export(request: Request, period: Literal["24h", "7d", "30d", "month", "all"] = "all",
                 rows: Literal["calls", "days"] = "calls") -> StreamingResponse:
    """`calls`: one line for each call still kept. `days`: the sums of each day, which are kept longer."""
    pool, at = request.app.state.store.pool, _now(request)
    async with pool.connection() as conn:
        zone = await _zone(request, conn)
    since = None if period == "all" else report.span(period, at, zone).since

    async def lines() -> AsyncIterator[str]:
        out = io.StringIO()
        write = csv.writer(out)
        write.writerow(store.CALL_COLUMNS if rows == "calls" else store.DAY_COLUMNS)
        async with pool.connection() as conn:
            pages = store.calls(conn, since, at) if rows == "calls" else store.day_sums(conn, since, at, zone)
            async for page in pages:
                write.writerows([v.isoformat() if isinstance(v, date) else v for v in row] for row in page)
                yield out.getvalue()
                out.seek(0)
                out.truncate(0)
        yield out.getvalue()

    return StreamingResponse(lines(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="ai-usage-{rows}.csv"'})


async def _up_to_date(request: Request) -> Ledger | NoLedger:
    """The ledger with the last calls written, so the figures have the call that was made a moment ago."""
    kept = ledger(request.app)
    if isinstance(kept, Ledger):
        await kept.flush()
    return kept


async def _zone(request: Request, conn) -> str:
    return await store.zone(conn, device_zone(request.app.state.settings))


def _now(request: Request) -> datetime:
    clock = getattr(request.app.state, "clock", None)
    return clock() if clock is not None else rules.now()
