"""What Vox goes on with by itself (VOX-RSP, VOX-WCH). Personal product only.

    GET   /v1/responsibilities              those that go on, then those that ended in the last month, with how often each was looked
                                            after, the last look, the next one, its sources, and what was found last
    GET   /v1/responsibilities/{id}         one, with every finding, also those that were not told and why, what was told and with which
                                            receipt, and its changes of state
    POST  /v1/responsibilities/{id}/stop    it ends. Also /pause and /resume (which starts one again that has ended)
    PATCH /v1/responsibilities/{id}         how often, whether it may make a sound in the quiet hours, the company's own news page

One is begun by words only: "watch the news for ...", in a conversation or in Ask, because it is read back first. A title and a
sentence of a page are null when the response gate refuses them. A link is http or https.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from app.local.errors import InvalidRequestError, NotFoundError
from app.local.outbox.store import Outbox
from app.local.responsibilities import lines, report, service, sources
from app.local.responsibilities import store as s
from app.local.responsibilities.look import now_of
from app.local.routers._control import may_change, personal_only
from app.local.voice.adapters.gate_policy import passes

router = APIRouter(prefix="/v1/responsibilities", tags=["responsibilities"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
ENDED_FOR = timedelta(days=30)

State = Literal["active", "paused", "failing", "done", "cancelled"]


class WatchSource(BaseModel):
    id: str
    name: str
    record: bool                        # it is the company's own word
    state: Literal["waiting", "ok", "failing"]
    lastGoodAt: datetime | None
    reasonCode: str | None


class WatchFinding(BaseModel):
    id: str
    publisher: str
    title: str | None
    url: str
    publishedAt: datetime | None
    foundAt: datetime
    kind: Literal["happened", "announced", "rumour", "denied", "opinion", "old", "other", "unchecked"]
    record: bool
    restsOn: str | None                 # the words of the text that this was judged by
    told: bool
    reasonCode: Literal["before", "repeats", "ended", "opinion", "old", "other", "denied"] | None     # why it was not told


class Responsibility(BaseModel):
    id: str
    kind: Literal["watching"] = "watching"
    title: str                          # what it is about, in words
    subject: str
    state: State
    everySeconds: int
    until: datetime | None
    mayWake: bool
    feed: str | None
    createdAt: datetime
    looks: int                          # counted over the looks that a source answered
    lastLookAt: datetime | None
    nextLookAt: datetime | None
    endedAt: datetime | None
    endedBy: Literal["event", "date", "person"] | None
    signs: int
    latest: WatchFinding | None         # the last that was told
    sources: list[WatchSource]


class ResponsibilityList(BaseModel):
    items: list[Responsibility]


class ToldTry(BaseModel):
    channel: str
    state: str
    at: datetime | None


class ToldItem(BaseModel):
    stage: str
    title: str
    text: str | None
    at: datetime
    state: str
    tries: list[ToldTry]


class StateChange(BaseModel):
    state: State
    by: Literal["person", "engine"]
    reasonCode: str | None
    at: datetime


class ResponsibilityDetail(Responsibility):
    words: str
    failedLooks: int
    findings: list[WatchFinding]
    told: list[ToldItem]
    changes: list[StateChange]


class ResponsibilityChange(BaseModel):
    everySeconds: int | None = Field(None, ge=300, le=7 * 86400)
    mayWake: bool | None = None
    feed: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None      # empty: none


def _finding(app, f: s.Finding) -> WatchFinding:
    reason = report.left_out(f)
    return WatchFinding(id=f.id, publisher=f.publisher, title=f.title if passes(app, f.title) else None, url=f.url, publishedAt=f.published_at,
                        foundAt=f.found_at, kind=f.kind, record=f.record, restsOn=f.rests_on if f.rests_on and passes(app, f.rests_on) else None,
                        told=reason is None, reasonCode=reason)


async def _view(app, w: s.Watch) -> dict:
    store = s.Store.for_app(app)
    looks, states, findings = await store.looks(w.id), await store.sources(w.id), await store.findings(w.id)
    told = [f for f in findings if report.left_out(f) is None]
    where = []
    for x in sources.for_watch(app, w):
        at = states.get(x.id)
        where.append(WatchSource(id=x.id, name=x.name, record=x.record, state="waiting" if at is None or at.good_at is None and not at.failures else "failing" if at.failures else "ok",
                                 lastGoodAt=at.good_at if at else None, reasonCode=at.error if at and at.failures else None))
    return {"id": w.id, "title": lines.capital(lines.topic(w)), "subject": w.subject, "state": w.state, "everySeconds": w.every_s, "until": w.until_at, "mayWake": w.wakes,
            "feed": w.feed, "createdAt": w.created_at, "looks": looks.done, "failedLooks": looks.failed, "lastLookAt": looks.last_at,
            "nextLookAt": w.next_look_at if w.state in s.LOOKED_AFTER else None, "endedAt": w.ended_at, "endedBy": w.ended_by,
            "signs": len([f for f in findings if f.kind in s.SIGNS and f.fate in (s.TOLD, s.REPEATS)]),
            "latest": _finding(app, told[-1]) if told else None, "sources": where, "_findings": findings}


async def _found(request: Request, watch_id: str) -> s.Watch:
    try:
        found = await s.Store.for_app(request.app).get(str(uuid.UUID(watch_id)))
    except ValueError:
        found = None
    if found is None:
        raise NotFoundError(f"responsibility {watch_id} not found")
    return found


@router.get("", response_model=ResponsibilityList)
async def list_responsibilities(request: Request) -> ResponsibilityList:
    app = request.app
    store = s.Store.for_app(app)
    every = [*await store.live(), *await store.ended(now_of(app) - ENDED_FOR)]
    return ResponsibilityList(items=[Responsibility.model_validate(await _view(app, w)) for w in every])


@router.get("/{watch_id}", response_model=ResponsibilityDetail)
async def one_responsibility(request: Request, watch_id: str) -> ResponsibilityDetail:
    app, w = request.app, await _found(request, watch_id)
    seen, store, outbox = await _view(app, w), s.Store.for_app(app), Outbox.for_app(app)
    told = [ToldItem(stage=n.key.split(":")[2], title=lines.TITLES.get(n.key.split(":")[2], ""), text=n.text, at=n.created_at, state=n.state,
                     tries=[ToldTry(channel=t.channel, state=t.state, at=t.ended_at or t.began_at) for t in await outbox.tries(n.id)])
            for n in await outbox.all_about(w.id)]
    changes = [StateChange(state=state, by=by, reasonCode=reason, at=at) for state, by, reason, at in await store.changes(w.id)]
    return ResponsibilityDetail.model_validate(seen | {"words": w.words, "findings": [_finding(app, f) for f in reversed(seen["_findings"])], "told": told, "changes": changes})


@router.post("/{watch_id}/{act}", response_model=Responsibility, dependencies=_CHANGES)
async def act_on(request: Request, watch_id: str, act: Literal["stop", "pause", "resume"]) -> Responsibility:
    app, w = request.app, await _found(request, watch_id)
    after = await (service.again(app, w.id) if act == "resume" else service.stop(app, w.id, pause=act == "pause"))
    return Responsibility.model_validate(await _view(app, after or w))


@router.patch("/{watch_id}", response_model=Responsibility, dependencies=_CHANGES)
async def change(request: Request, watch_id: str, body: ResponsibilityChange) -> Responsibility:
    app, w = request.app, await _found(request, watch_id)
    if body.feed and (urlsplit(body.feed).scheme != "https" or not urlsplit(body.feed).hostname):
        raise InvalidRequestError("the address of a news page begins with https://")
    after = await service.change(app, w.id, every_s=body.everySeconds, wakes=body.mayWake, feed=body.feed)
    return Responsibility.model_validate(await _view(app, after or w))
