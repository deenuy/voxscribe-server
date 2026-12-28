"""The local AI for somebody who looks at it: the machine, its models, how the last reply was written, and a short test.

    GET    /v1/runtime             the machine and one row for each model
    GET    /v1/runtime/activity    the newest reply and the newest test, from memory: cheap enough to follow one that runs
    POST   /v1/runtime/test        begin a test; DELETE stops it

`/v1/engine/status` stays the small answer that is asked for every few seconds. These are facts about one person's use,
so they are theirs alone, and are asked for with their identity where the engine keeps people apart. Times, counts,
codes and names of models: never a word of what was asked or answered.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.local import machine, runtime_models, speed_test, tenancy
from app.local import runtime_status as rt
from app.local.routers._control import may_change
from app.local.runtime_models import ModelView
from app.local.usage import answers, meter
from app.local.usage.ledger import ledger

router = APIRouter(prefix="/v1/runtime", tags=["runtime"])


class Device(BaseModel):
    name: str                       # its maker's name for it, never the name its owner gave it
    kind: machine.Kind


class ModelServer(BaseModel):
    name: str
    reachable: bool


class RuntimeView(BaseModel):
    device: Device
    runtime: ModelServer
    models: list[ModelView]
    loaded: int                     # of `models`
    updatedAt: datetime


class Sample(BaseModel):
    ms: int                         # since the request
    pieces: int                     # that had come by then. A model server sends about one token in a piece


class AnswerView(BaseModel):
    """How one answer was written. What was not measured is null."""

    id: str
    model: str
    modelName: str
    state: answers.State            # waiting: no word yet. stopped: given up on the way, for one because the person spoke
    errorCode: str | None
    at: datetime
    firstTokenMs: int | None        # from the request, by the engine's clock
    tokens: int | None              # counted by the model server
    tokensPerSecond: float | None   # over the time the model server wrote
    loadMs: int | None              # reading the model into memory first, by the model server's clock
    coldStart: bool | None
    samples: list[Sample]           # at most 128


class TestView(BaseModel):
    id: str
    # gave_way: somebody was talking to the assistant, or began to
    state: speed_test.State
    measured: AnswerView


class Activity(BaseModel):
    reply: AnswerView | None        # null: none since the engine started, or this product keeps no record
    test: TestView | None


def _answer(answer: answers.Answer) -> AnswerView:
    return AnswerView(**answers.view(answer), modelName=runtime_models.readable(answer.model))


def _test(test: speed_test.SpeedTest) -> TestView:
    return TestView(id=test.id, state=test.state, measured=_answer(test.answer))


@router.get("", response_model=RuntimeView)
async def get_runtime(request: Request) -> RuntimeView:
    state = request.app.state
    settings, speech = state.settings, state.providers.get("asr")
    pretend = settings.providers == "fake"

    async def ask() -> dict | None:
        return None if pretend else await rt.probe_runtime(settings.ollama_host)

    probe, name = await asyncio.gather(ask(), machine.machine())
    asked = getattr(state, "runtime_start_requested_at", None)
    models = runtime_models.rows(
        settings=settings, probe=probe, speech=speech, speech_usable=speech is not None,
        starting=asked is not None and time.time() - asked < rt.START_GRACE_S, waited_for=meter.waited_for())
    return RuntimeView(
        device=Device(name=name, kind=machine.kind(name)),
        runtime=ModelServer(name="fake" if pretend else "ollama", reachable=pretend or probe is not None),
        models=models, loaded=sum(m.state == "loaded" for m in models), updatedAt=datetime.now(UTC))


@router.get("/activity", response_model=Activity)
async def get_activity(request: Request) -> Activity:
    reply, test = ledger(request.app).answers.newest(tenancy.current_tenant()), speed_test.newest(request.app)
    return Activity(reply=reply and _answer(reply), test=test and _test(test))


@router.post("/test", response_model=TestView, status_code=202, dependencies=[Depends(may_change)])
async def start_test(request: Request) -> TestView:
    """Safe to repeat: a second request gets the test that is under way."""
    return _test(speed_test.start(request.app))


@router.delete("/test", response_model=Activity, dependencies=[Depends(may_change)])
async def stop_test(request: Request) -> Activity:
    await speed_test.cancel(request.app)
    return await get_activity(request)
