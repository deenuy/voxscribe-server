"""Work that comes back (VOX-GOL-005, app/local/ask/routines/). Personal product only.

    GET    /v1/routines               the active ones, then the paused, each with its last time and its next
    POST   /v1/routines               a routine that researches, as the person sets it out themselves
    GET    /v1/routines/{id}          one, with what came of each time
    PATCH  /v1/routines/{id}          on or off, its name, what it looks for, the words that leave, when, where it is told
    DELETE /v1/routines/{id}          gone with its history. What it put into conversations stays
    POST   /v1/routines/{id}/run      once now. It answers at once with the number of the time; GET .../runs has the result.
                                      {"announce": true}: Vox also says aloud that it is in, as soon as nobody speaks
    GET    /v1/routines/{id}/runs     what came of each time: the result as it was written, and each find with its checked address
                                      and whether the person saved or skipped it
    POST   /v1/routines/{id}/runs/{number}/mark     the person saves or skips a find of that time, or takes that back
    POST   /v1/routines/{id}/seen     the person opened what it found. It is read everywhere

A routine is also begun by words in Ask, where it is read back first and needs a yes. POST needs no read-back: the caller wrote
every part of it, the search words included. What is new here is behind a switch (VOXSCRIBE_RESEARCH_ROUTINES); with it off, POST,
run and the new parts of PATCH answer 409, and the list says so (`research`).
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from app.local.ask import web
from app.local.ask.routines import boards, facts, research, service, words
from app.local.ask.routines import store as s
from app.local.context import device_zone, zone
from app.local.errors import ConflictError, InvalidRequestError, NotFoundError
from app.local.routers._control import may_change, personal_only
from app.local.tools import web_search

router = APIRouter(prefix="/v1/routines", tags=["routines"], dependencies=[Depends(personal_only)])
_CHANGES = [Depends(may_change)]
_Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
_Long = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=2000)]
_Source = Annotated[str, StringConstraints(strip_whitespace=True, pattern=rf"^(?:web|{'|'.join(boards.BOARDS)})(?::[A-Za-z0-9][A-Za-z0-9._-]{{0,79}})?$")]
_Day = Annotated[int, Field(ge=1, le=7)]
_Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]
Outcome = Literal["new", "nothing_new", "failed", "network_off"]
OFF = "routines that research are switched off on this engine"


class RoutineItem(BaseModel):
    title: str
    url: str                        # opened in that run, and open then
    fields: dict[str, str]          # what the page itself said: pay, equity, builds, stage, location, visa, posted, company
    verifiedAt: datetime
    key: str = ""                   # its name for POST .../mark
    saved: bool = False             # the person said "save it"
    skipped: bool = False           # the person said "skip that"


class RoutineRun(BaseModel):
    number: int
    dueAt: datetime
    startedAt: datetime
    endedAt: datetime | None        # null: under way, or cut off
    outcome: Outcome | None
    found: int                      # pages that were not seen before
    shown: int
    runId: str | None               # its answer in Ask
    attempts: int = 0
    error: str | None = None        # why it did not work, as a code
    manual: bool = False            # the person asked for this time
    announce: bool = False          # and asked to be told aloud about it
    seenAt: datetime | None = None
    summary: str | None = None      # the result as it was written, in the routine's form
    counts: dict[str, int] = {}     # what was searched, opened, left out and checked
    items: list[RoutineItem] = []


class Schedule(BaseModel):
    """`cron`: one time of day on weekdays, such as "0 8 * * 1-5". Or `days` (1 Monday to 7 Sunday) and `time`. `timezone`: an IANA name;
    not said: the engine's."""

    cron: str | None = Field(None, max_length=60)
    days: list[_Day] | None = Field(None, min_length=1, max_length=7)
    time: str | None = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str | None = Field(None, max_length=64)


class Delivery(BaseModel):
    chat: bool = True               # the whole result in the routine's own conversation
    voice_prompt: bool = True       # one spoken sentence when the person is next there; never on a quiet day
    notification: bool = True       # a banner, and the phone while no app is connected
    briefing: bool = True           # the card "From your routines"
    spoken_name: _Short = ""        # what Vox calls it aloud. Empty: its name
    item_word: _Short = ""          # what one find is called, such as "roles"


class Budget(BaseModel):
    max_minutes: int = Field(research.MINUTES, ge=1, le=30)
    max_fetches: int = Field(research.FETCHES, ge=1, le=60)


class RoutineNew(BaseModel):
    name: _Name
    instruction: _Long              # what to look for and what to leave out. It stays on the engine's computer
    schedule: Schedule
    sources: list[_Source] = Field(list(research.SOURCES), min_length=1, max_length=12)
    searches: list[_Line] | None = Field(None, min_length=1, max_length=3, description="The words that leave. Not said: made from what the instruction says about the thing, never about the person.")
    output_template: str = Field("", max_length=facts.TEMPLATE_CHARS)
    max_items: int = Field(5, ge=1, le=10)
    dedupe: bool = True
    quiet_if_empty: bool = True
    delivery: Delivery = Delivery()
    budget: Budget = Budget()


class ScheduleOut(BaseModel):
    cron: str
    timezone: str


class DeliveryOut(BaseModel):
    chat: bool
    voicePrompt: bool
    notification: bool
    briefing: bool
    spokenName: str
    itemWord: str


class BudgetOut(BaseModel):
    maxMinutes: int
    maxFetches: int


class Routine(BaseModel):
    id: str
    title: str
    task: str
    searches: list[str]             # exactly the words that leave this machine
    sentTo: str
    about: str                      # what the person said about themselves for it. It stays on the engine's computer
    days: list[int]                 # 1 Monday to 7 Sunday
    time: str                       # HH:MM in `zone`
    when: str
    zone: str
    active: bool
    nextAt: datetime | None
    threadId: str
    agentId: str | None = None      # the agent that it belongs to; none: Vox itself
    createdAt: datetime
    lastOutcome: Outcome | None = None
    lastAt: datetime | None = None
    kind: Literal["web", "research"] = "web"
    schedule: ScheduleOut
    sources: list[str] = []
    outputTemplate: str = ""        # empty: the usual form (`usualTemplate`)
    usualTemplate: str = facts.TEMPLATE
    maxItems: int = 5
    dedupe: bool = True
    quietIfEmpty: bool = True
    delivery: DeliveryOut
    budget: BudgetOut
    working: bool = False           # a time of it runs now
    unread: int = 0                 # times with something new that the person has not opened
    latest: RoutineRun | None = None        # its last time that ended, with what it found


class RoutineDetail(Routine):
    runs: list[RoutineRun]


class RoutineList(BaseModel):
    items: list[Routine]
    most: int = s.MOST              # active at a time
    research: bool = False          # whether this engine has routines that research (VOXSCRIBE_RESEARCH_ROUTINES)


class RoutineRuns(BaseModel):
    items: list[RoutineRun]


class RunStarted(BaseModel):
    number: int


class RunNow(BaseModel):
    announce: bool = False          # Vox says aloud that it is in, although the person started it themselves


class Mark(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    mark: Literal["save", "skip", "clear"]


class RoutineChange(BaseModel):
    active: bool | None = None
    title: _Name | None = None
    task: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=400)] | None = None
    searches: list[_Line] | None = Field(None, min_length=1, max_length=3)
    about: str | None = Field(None, max_length=2000)
    days: list[_Day] | None = Field(None, min_length=1, max_length=7)
    time: str | None = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    # Of a routine that researches. `name` and `instruction` are `title` and `task` by the names that POST has.
    name: _Name | None = None
    instruction: _Long | None = None
    schedule: Schedule | None = None
    sources: list[_Source] | None = Field(None, min_length=1, max_length=12)
    output_template: str | None = Field(None, max_length=facts.TEMPLATE_CHARS)
    max_items: int | None = Field(None, ge=1, le=10)
    dedupe: bool | None = None
    quiet_if_empty: bool | None = None
    delivery: Delivery | None = None
    budget: Budget | None = None


def _run(x: dict, items: dict[str, list[dict]]) -> dict:
    return {"number": x["number"], "dueAt": x["due_at"], "startedAt": x["started_at"], "endedAt": x["ended_at"], "outcome": x["outcome"], "found": x["found"], "shown": x["shown"],
            "runId": x["ask_run_id"], "attempts": x["attempts"], "error": x["error"], "manual": x["manual"], "announce": x["announce"], "seenAt": x["seen_at"], "summary": x["summary"],
            "counts": {k: v for k, v in (x["counts"] or {}).items() if isinstance(v, int)},
            "items": [{"title": i["title"], "url": i["url"], "fields": {k: str(v) for k, v in i["fields"].items()}, "verifiedAt": i["verified_at"], "key": i["key"], "saved": i["saved"], "skipped": i["skipped"]}
                      for i in items.get(x["id"], [])]}


def _out(app, r: s.Routine, runs: list[dict], items: dict[str, list[dict]]) -> dict:
    told = [_run(x, items) for x in runs]
    last = next((x for x in told if x["outcome"]), None)
    minutes, addresses = research.limits(r)
    sent = web_search.SENT_TO if not any(b in " ".join(r.sources) for b in boards.BOARDS) else f"{web_search.SENT_TO}; the name of a company's board to {boards.SENT_TO}"
    return {"id": r.id, "title": r.title, "task": r.task, "searches": list(r.searches), "sentTo": sent,
            "about": r.about, "days": sorted(r.days), "time": f"{r.at_minute // 60:02d}:{r.at_minute % 60:02d}", "when": str(words.When(r.days, r.at_minute)), "zone": r.zone,
            "active": r.state == s.ACTIVE, "nextAt": r.next_at, "threadId": r.thread_id, "agentId": r.agent_id, "createdAt": r.created_at,
            "lastOutcome": last["outcome"] if last else None, "lastAt": last["endedAt"] if last else None,
            "kind": r.kind, "schedule": {"cron": words.cron(r.days, r.at_minute), "timezone": r.zone}, "sources": list(r.sources), "outputTemplate": r.template,
            "maxItems": r.max_items, "dedupe": r.dedupe, "quietIfEmpty": r.quiet_if_empty,
            "delivery": {"chat": research.wants(r, "chat"), "voicePrompt": research.wants(r, "voice_prompt"), "notification": research.wants(r, "notification"),
                         "briefing": research.wants(r, "briefing"), "spokenName": str(r.delivery.get("spoken_name") or ""), "itemWord": str(r.delivery.get("item_word") or "")},
            "budget": {"maxMinutes": minutes, "maxFetches": addresses}, "working": service.working(app, r.id),
            "unread": sum(1 for x in told if x["outcome"] == s.NEW and x["seenAt"] is None and r.kind == s.RESEARCH), "latest": last, "runs": told}


async def _one(request: Request, routine: str) -> RoutineDetail:
    store = s.Store.for_app(request.app)
    r = await store.get(routine)
    if r is None:
        raise NotFoundError("there is no routine with that id")
    return RoutineDetail.model_validate(_out(request.app, r, await store.history(r.id), await store.items(r.id)))


def _researches(app) -> None:
    if not research.on(app):
        raise ConflictError(OFF)


def _when(app, said: Schedule) -> dict:
    """The columns that a schedule stands for. Only what was said: a change of the time keeps the days."""
    found: dict = {}
    if said.cron is not None:
        read = words.from_cron(said.cron)
        if read is None:
            raise InvalidRequestError("schedule.cron: one time of day on chosen weekdays, such as \"0 8 * * 1-5\"")
        found["days"], found["at_minute"] = read
    if said.days is not None:
        found["days"] = tuple(sorted(set(said.days)))
    if said.time is not None:
        found["at_minute"] = int(said.time[:2]) * 60 + int(said.time[3:])
    if said.timezone is not None:
        name = said.timezone.strip()
        if not name or zone(name).key != name:
            raise InvalidRequestError("schedule.timezone: a name such as Europe/Lisbon")
        found["zone"] = name
    return found


async def _searches(app, said: list[str]) -> tuple[str, ...]:
    names = await web.names_of(app)
    found = tuple(x for x in (web.clean(words_, names) for words_ in said) if x)
    if not found:
        raise InvalidRequestError("words to search for are needed")
    return found


@router.get("", response_model=RoutineList)
async def list_routines(request: Request) -> RoutineList:
    store = s.Store.for_app(request.app)
    return RoutineList.model_validate({"items": [_out(request.app, r, await store.history(r.id), await store.items(r.id)) for r in await store.all()],
                                       "research": research.on(request.app)})


@router.post("", response_model=RoutineDetail, status_code=201, dependencies=_CHANGES)
async def create_routine(request: Request, body: RoutineNew) -> RoutineDetail:
    app = request.app
    _researches(app)
    when = _when(app, body.schedule)
    if "days" not in when or "at_minute" not in when:
        raise InvalidRequestError("schedule: `cron`, or `days` and `time`")
    searches = await research.searches_for(app, body.instruction, body.searches)
    if not searches:
        raise InvalidRequestError("words to search for are needed: name them in `searches`")
    made = await service.create(app, title=body.name, task=body.instruction, searches=searches, days=when["days"], at_minute=when["at_minute"],
                                zone=when.get("zone") or device_zone(app.state.settings), sources=tuple(dict.fromkeys(body.sources)), template=body.output_template.strip(),
                                max_items=body.max_items, dedupe=body.dedupe, quiet_if_empty=body.quiet_if_empty, delivery=body.delivery.model_dump(), budget=body.budget.model_dump())
    if made == "already":
        raise ConflictError("another routine has this name")
    if made == service.FULL:
        raise ConflictError(f"at most {s.MOST} routines can be active")
    return await _one(request, made.id)


@router.get("/{routine}", response_model=RoutineDetail)
async def one_routine(request: Request, routine: uuid.UUID) -> RoutineDetail:
    return await _one(request, str(routine))


@router.patch("/{routine}", response_model=RoutineDetail, dependencies=_CHANGES)
async def change_routine(request: Request, routine: uuid.UUID, body: RoutineChange) -> RoutineDetail:
    app = request.app
    values = body.model_dump(exclude_none=True, include={"title", "task", "about"})
    for name, column in (("name", "title"), ("instruction", "task"), ("output_template", "template"), ("max_items", "max_items"), ("dedupe", "dedupe"), ("quiet_if_empty", "quiet_if_empty")):
        if (given := getattr(body, name)) is not None:
            values[column] = given.strip() if isinstance(given, str) else given
    if body.sources is not None:
        values["sources"] = tuple(dict.fromkeys(body.sources))
    if body.delivery is not None:
        values["delivery"] = body.delivery.model_dump()
    if body.budget is not None:
        values["budget"] = body.budget.model_dump()
    if body.schedule is not None:
        values.update(_when(app, body.schedule))
    if values.keys() & {"template", "max_items", "dedupe", "quiet_if_empty", "sources", "delivery", "budget", "zone"}:
        _researches(app)
    if body.time is not None:
        values["at_minute"] = int(body.time[:2]) * 60 + int(body.time[3:])
    if body.days is not None:
        values["days"] = tuple(sorted(set(body.days)))
    if body.searches is not None:
        values["searches"] = await _searches(app, body.searches)
    if (title := values.get("title")) is not None and (same := await s.Store.for_app(app).named(title)) is not None and same.id != str(routine):
        raise ConflictError("another routine has this name")
    changed = await service.change(app, str(routine), active=body.active, **values)
    if changed is None:
        raise NotFoundError("there is no routine with that id")
    if changed == service.FULL:
        raise ConflictError(f"at most {s.MOST} routines can be active")
    return await _one(request, str(routine))


@router.delete("/{routine}", status_code=204, dependencies=_CHANGES)
async def delete_routine(request: Request, routine: uuid.UUID) -> Response:
    """Idempotent."""
    await service.remove(request.app, str(routine))
    return Response(status_code=204)


@router.post("/{routine}/run", response_model=RunStarted, status_code=202, dependencies=_CHANGES)
async def run_routine(request: Request, routine: uuid.UUID, body: RunNow | None = None) -> RunStarted:
    """Once now, beside its rhythm. 409 while a time of it runs, and for a routine that does not research."""
    _researches(request.app)
    return RunStarted(number=await service.research_now(request.app, str(routine), announce=bool(body and body.announce)))


@router.get("/{routine}/runs", response_model=RoutineRuns)
async def routine_runs(request: Request, routine: uuid.UUID) -> RoutineRuns:
    return RoutineRuns(items=(await _one(request, str(routine))).runs)


@router.post("/{routine}/seen", response_model=RoutineDetail, dependencies=_CHANGES)
async def routine_seen(request: Request, routine: uuid.UUID, number: Annotated[int | None, Query(ge=1, le=2_000_000_000)] = None) -> RoutineDetail:
    """The person opened what it found: this time, or without `number` every time. Its notifications are settled with it."""
    if not await service.seen(request.app, str(routine), number):
        raise NotFoundError("there is no routine with that id")
    return await _one(request, str(routine))


@router.post("/{routine}/runs/{number}/mark", response_model=RoutineDetail, dependencies=_CHANGES)
async def mark_find(request: Request, routine: uuid.UUID, number: Annotated[int, Path(ge=1, le=2_000_000_000)], body: Mark) -> RoutineDetail:
    """The person saves or skips a find of that time (the one takes the other back), or clears the mark. Said to Vox, it is the same."""
    store = s.Store.for_app(request.app)
    run = await store.run(str(routine), number)
    if run is None or not await store.mark(run["id"], body.key, body.mark, service.now_of(request.app)):
        raise NotFoundError("there is no such find")
    await service.tell(request.app, str(routine))
    return await _one(request, str(routine))
