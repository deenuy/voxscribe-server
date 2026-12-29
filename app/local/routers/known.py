"""What Vox knows about the person, as one page (app/local/memory_store/known.py, docs/tools/memory.md).

    GET  /v1/memory/known         the items under their headings, what waits for the person, and which projects have a memory
    GET  /v1/memory/known/text    the same as a file of plain text, made when it is asked for and kept nowhere
    POST /v1/memory               the person adds something in their own words
    PUT  /v1/memory/learning      the switch: may Vox propose what to keep from what is typed in Ask. Off until it is turned on

One item is changed, confirmed and forgotten with the routes of every remembered item (memory.py). Personal product only.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from app.local.context import device_zone, zone
from app.local.errors import InvalidRequestError
from app.local.memory_store import known, records, service, voice
from app.local.memory_store.noticed import AT_MOST_A_DAY, Noticed
from app.local.memory_store.uses import Uses
from app.local.routers._control import may_change, personal_only
from app.local.routers.memory import MemoryItem, _views
from app.local.store_projects import ProjectStore
from app.local.tools.builtin import MAX_REMEMBERED

router = APIRouter(prefix="/v1/memory", tags=["memory"], dependencies=[Depends(personal_only)])

Heading = Literal["you", "people", "work", "preferences", "household", "other"]


class FromAsk(BaseModel):
    id: str
    title: str


class KnownItem(MemoryItem):
    heading: Heading
    confirmed: bool                 # the person wrote it, said it or said yes to it
    usedThisMonth: int              # answers in this calendar month that used it, by voice and in Ask
    asks: str | None                # a proposal as the question to the person; nothing uses it before their yes
    askedIn: FromAsk | None         # the conversation with Ask that it came from; null when there was none or it is gone


class KnownGroup(BaseModel):
    id: Heading
    title: str
    items: list[KnownItem]          # in use, the newest first


class ProjectWithMemory(BaseModel):
    id: str
    name: str
    items: int


class Switch(BaseModel):
    on: bool


class Learning(Switch):
    since: datetime | None          # no question from before is ever read; null while it is off
    mostADay: int = AT_MOST_A_DAY
    daysToAnswer: int = records.PROPOSAL_DAYS


class KnownPage(BaseModel):
    learning: Learning
    groups: list[KnownGroup]        # only those with something in them
    newThisWeek: list[str]          # ids of items that are in `groups` too; empty when nothing is older
    waiting: list[KnownItem]        # proposals, what was held back and what contradicts something
    projects: list[ProjectWithMemory]
    more: bool                      # there are older items; GET /v1/memory has them


class NewKnown(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_REMEMBERED)


async def _shown(request: Request, store: known.Known, items: list[records.Item]) -> list[KnownItem]:
    midnight = datetime.now(zone(device_zone(request.app.state.settings))).replace(hour=0, minute=0, second=0, microsecond=0)
    used = await Uses.for_app(request.app).counts(midnight.replace(day=1))
    titles = await ProjectStore(request.app.state.store.pool).session_titles([i.source_ref for i in items if i.source_ref])
    return [KnownItem(**view.model_dump(), heading=known.group_of(item), confirmed=known.confirmed(item), usedThisMonth=used.get(item.root_id, 0), asks=known.asks(item),
                      askedIn={"id": item.source_ref, "title": titles[item.source_ref]} if item.source_ref in titles else None)
            for view, item in zip(await _views(store, items), items, strict=True)]


@router.get("/known", response_model=KnownPage)
async def what_is_known(request: Request) -> KnownPage:
    store = known.Known.for_app(request.app)
    page = await store.page()
    shown = {i.id: i for i in await _shown(request, store, page.items)}
    since = await Noticed.for_app(request.app).learning()
    return KnownPage(
        learning=Learning(on=since is not None, since=since),
        groups=[KnownGroup(id=group, title=known.TITLES[group], items=[shown[i.id] for i in items]) for group, items in page.groups.items() if items],
        newThisWeek=[i.id for i in page.new], waiting=[shown[i.id] for i in page.waiting],
        projects=[ProjectWithMemory(id=key, name=name, items=n) for key, name, n in page.projects], more=page.more)


@router.get("/known/text", response_class=PlainTextResponse)
async def known_as_text(request: Request) -> PlainTextResponse:
    page = await known.Known.for_app(request.app).page()
    return PlainTextResponse(known.as_text(page, zone(device_zone(request.app.state.settings))),
                             headers={"Content-Disposition": 'attachment; filename="what-vox-knows.txt"'})


@router.post("", response_model=KnownItem, status_code=201, dependencies=[Depends(may_change)])
async def tell(request: Request, body: NewKnown) -> KnownItem:
    """The person's own words, so nothing is trusted more. One the scan finds something in waits for their yes, as anywhere."""
    content = " ".join(body.content.replace("\x00", "").split())
    content = (voice.match_remember(content) or {"what": content})["what"]      # "Remember that ..." is written here too
    if len(content) < 2:
        raise InvalidRequestError("content: is empty")
    subject, predicate = voice.fact_of(content)
    item = await service.remember(request.app, records.NewItem(
        scope=records.PERSON, type=records.SEMANTIC, content=content[0].upper() + content[1:], source_kind=records.OWNER,
        subject=subject, predicate=predicate))
    return (await _shown(request, known.Known.for_app(request.app), [item]))[0]


@router.put("/learning", response_model=Learning, dependencies=[Depends(may_change)])
async def switch_learning(request: Request, body: Switch) -> Learning:
    """Turned on, it begins from now: what was asked while it was off is never read. What waits for an answer stays."""
    since = await Noticed.for_app(request.app).set_learning(body.on)
    return Learning(on=since is not None, since=since)
