"""Ask VoxScribe (app/local/ask/, docs/ask.md).

    GET    /v1/ask                          where it can look now, and why not elsewhere; first questions
    POST   /v1/ask                          a question. The answer comes as server-sent events and goes on without a reader
    GET    /v1/ask/runs/{id}/live           the same events again from the first one; 404 when it is not being made now
    POST   /v1/ask/runs/{id}/stop           end it. Leaving the page does not
    PUT    /v1/ask/runs/{id}/feedback       the person's thumb, with reasons
    GET    /v1/ask/runs/{id}/sources/{n}    what a citation opens, read again from where it is kept
    GET    /v1/ask/threads/{id}             a conversation; `answer` is null while one is made, or when it was cut off
    GET    /v1/ask/recent                   the newest questions and searches; PUT pins one, DELETE removes it for good
    POST   /v1/ask/search                   the same places without a model
    POST   /v1/ask/actions/{id}             a yes or a no to an action card, or a yes to changed values
    PUT    /v1/ask/runs/{id}/card           put the question back away, or say no to it. A yes is a question of its own: POST with `picked`

The events: `started` {id, threadId, ms}, `ack` {text, intent}: said at once, `card` {card}: a question back, after `done`, `blocks` {blocks}: the answer in parts, just before `done`, `follow_ups` {followUps}: what may be asked next, `closer` {text}: the offer after the answer, `doing` {text, intent}, `step`, `sources`, `notice`, `reset` (a draft begins), `token` {text}: of a reply in conversation (intent `talk`) one checked sentence, `done` (the
whole run), `error` {code, text}. A step with the name `suggest` comes after `done`.

A message can have an id that the app made (`messageId`), which is then the id of its run. Sent a second time, because the connection went before the
app heard anything, it is not asked again: the run that exists is told from its first event, or its kept answer. `messageIds` of GET /v1/ask says so.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.local.agents.models import ModelFailed
from app.local.answer_blocks import Block, FollowUp, ResultCard
from app.local.ask import cards, files, graph, opened, search, warm, yes
from app.local.ask import project as projects
from app.local.ask import start as first_page
from app.local.ask.answer import actions
from app.local.ask.live import Answers, Live
from app.local.ask.models import Models
from app.local.ask.store import AskStore
from app.local.ask.work.store import Store as Pages
from app.local.errors import ConflictError, EngineError, InvalidRequestError, NotFoundError
from app.local.memory_store.noticed import Noticed
from app.local.memory_store.uses import Uses
from app.local.routers._control import may_change
from app.local.routers.works import PageCard
from app.local.tools.network import product_mode

log = logging.getLogger(__name__)

MODES = ("personal", "ideascribe")
_READY: set[asyncio.Task] = set()


def in_this_product(request: Request) -> None:
    if product_mode(request.app) not in MODES:
        raise EngineError("mode_not_allowed", "Ask is not part of this product", 403)


router = APIRouter(prefix="/v1/ask", tags=["ask"], dependencies=[Depends(in_this_product)])
_CHANGES = [Depends(may_change)]


class AskSource(BaseModel):
    id: str
    name: str
    own: bool                       # VoxScribe's own data; else a tool of GET /v1/tools with this id
    state: Literal["ready", "off", "needs_setup", "degraded", "not_available", "not_in_ask"]
    reasonCode: str | None
    reason: str | None              # why it is not looked at, in a sentence
    configured: bool


class AskStart(BaseModel):
    sources: list[AskSource]
    questions: list[str]
    messageIds: bool = True         # a message with an id of its own can be sent again and is answered once. Older engines do not say it


class Picked(BaseModel):
    run: uuid.UUID
    key: str = Field(pattern="^[A-F]$")


class AskRequest(BaseModel):
    question: str = Field(max_length=2000)
    # Made by the app, one for each message, and the id of its run. The same one again begins nothing: it gives the run that there is.
    messageId: uuid.UUID | None = None
    threadId: uuid.UUID | None = None
    sources: list[str] = Field(default=[], max_length=40)       # ids of GET /v1/ask; empty: everything that is connected
    # A session of this project: it is looked in first. With "project" in `sources` nothing else is.
    projectId: str | None = Field(None, max_length=200)
    # Sources that the person added to this question, each `ready`. They are looked in first; `askedOf` has them as "file:<id>".
    files: list[str] = Field(default=[], max_length=files.MOST)
    # Who answers this question (/v1/personal-agents). A new chat is with this agent from then on. In one that goes on it is for this question alone.
    agentId: uuid.UUID | None = None
    # False: nothing of this question goes to the web, whatever it asks for. A skill or an option that was pressed is a request of its own.
    web: bool = True
    # The option of a card that was pressed. What it does is read from the card's row, and `question` is what it says.
    picked: Picked | None = None

    @field_validator("question")
    @classmethod
    def _said(cls, value: str) -> str:
        value = value.replace("\x00", "").strip()
        if len(value) < 2:
            raise ValueError("a question is needed")
        return value


class Notice(BaseModel):
    """What the person is told beside the answer. `tool` is the id of a page to open."""

    code: str
    text: str
    name: str | None
    tool: str | None


class PlaceCited(BaseModel):
    n: int
    kind: str                       # book, document, recording, idea, project, conversation, project_memory, a list
    source: str
    title: str
    page: int | None
    section: str
    locator: str
    docType: str
    ref: dict[str, Any]
    cited: bool = False


class Unsupported(BaseModel):
    text: str
    reason: str


class Rest(BaseModel):
    """The answer shows a part of what its first source has: GET .../sources/1 gives all of it."""

    label: str
    open: bool                      # true: show it at once, such as the page that was asked for


class Checks(BaseModel):
    answered: bool = False
    claims: int = 0
    supported: int = 0
    unsupported: list[Unsupported] = []
    unsure: list[Unsupported] = []  # they cite a passage that was cut, and its page could not be read
    complete: bool = False          # false: the check did not finish
    leftOut: int = 0                # sentences that no page backed: code took them out of the answer
    byCode: bool = False            # the answer is a list read out by code: no model wrote or judged it
    rest: Rest | None = None
    gapsChecked: bool = True        # false: whether something is missing was not checked to the end
    unchecked: int = 0              # short sentences with no citation and no number


class CardOption(BaseModel):
    key: str
    text: str
    no: bool = False                # it only puts the card away: PUT .../card with its key


class Card(BaseModel):
    """A question back, with options to press. The person may also answer in their own words."""

    question: str
    detail: str = ""                # lines "What: ..." to read before a yes
    options: list[CardOption]
    chosen: str | None = None
    dismissed: bool = False


class CardChange(BaseModel):
    key: str | None = Field(None, pattern="^[A-F]$")       # an option that says no; without one the card is put away


class AskRun(BaseModel):
    id: str
    threadId: str
    question: str
    answer: str | None              # null: it is being made, or it was stopped or cut off
    askedOf: list[str]
    sources: list[PlaceCited]
    steps: list[dict[str, Any]]
    checks: Checks
    gaps: list[str]                 # parts of the question that nothing was found for
    notices: list[Notice]
    ms: int | None
    projectId: str | None = None
    agentId: str | None = None      # the personal agent whose chat this is
    intent: str | None = None       # goal, research, draft, routine or lookup; null: asked before these were told apart
    ack: str | None = None
    card: Card | None = None
    routineId: str | None = None    # the routine that made it, and not the person
    workId: str | None = None       # long work that this request began (GET /v1/works/{id})
    pages: list[PageCard] = []      # pages that this answer brings
    good: bool | None
    createdAt: str
    blocks: list[Block] = []                # what the answer is made of when it is more than text (app/local/answer_blocks.py); empty: show `answer`
    followUps: list[FollowUp] = []
    closer: str | None = None       # the offer after the answer, when a card stands behind it (VOX-PSN-006)
    modality: Literal["text", "voice"] = "text"     # voice: a turn of a spoken conversation, kept so that it shows here


class ActionChanges(BaseModel):
    """What the person changed on the card. Times are of the card's own zone, without an offset."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=300)
    start: str | None = Field(None, max_length=20)
    end: str | None = Field(None, max_length=20)


class ActionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "cancel"]
    changes: ActionChanges | None = None


class AskThread(BaseModel):
    runs: list[AskRun]


class RecentItem(BaseModel):
    kind: Literal["ask", "search"]
    id: str
    text: str
    pinned: bool
    at: str
    projectId: str | None = None    # the project a conversation was held in
    projectName: str | None = None
    agentId: str | None = None
    spoken: bool = False            # it was begun by voice
    preview: str = ""               # how the last answer begins, on one line and without its marks


class RecentList(BaseModel):
    items: list[RecentItem]


class Pin(BaseModel):
    pinned: bool


class Stopped(BaseModel):
    ok: bool


class Verdict(BaseModel):
    good: bool | None               # null takes it back
    reasons: list[Literal["out_of_date", "inaccurate", "wrong_sources", "too_long", "too_short"]] = Field(default=[], max_length=5)
    comment: str = Field(default="", max_length=1000)


class Mark(BaseModel):
    start: int
    end: int


class Opened(PlaceCited):
    text: str                       # text from outside: show it as plain text
    mark: Mark | None               # where the passage stands in it
    cut: bool
    problem: str | None             # why it could not be read


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    sources: list[str] = Field(default=[], max_length=40)
    files: list[str] = Field(default=[], max_length=files.MOST)


class SearchHit(BaseModel):
    page: int | None
    section: str
    locator: str
    text: str
    ref: dict[str, Any]


class SearchGroup(BaseModel):
    source: str
    kind: str
    title: str
    about: str
    ref: dict[str, Any]
    hits: list[SearchHit]


class SearchResult(BaseModel):
    id: str
    groups: list[SearchGroup]
    notices: list[Notice]


def _store(request: Request) -> AskStore:
    return AskStore(request.app.state.store.pool)


def _events(live: Live) -> StreamingResponse:
    return StreamingResponse(live.read(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("", response_model=AskStart)
async def where_it_looks(request: Request) -> AskStart:
    _READY.add(job := asyncio.create_task(Models(request.app).ready(), name="ask-ready"))        # beside the page: nobody waits for it
    job.add_done_callback(_READY.discard)
    return AskStart.model_validate(await first_page.start(request.app))


@router.post("", dependencies=_CHANGES)
async def ask(request: Request, body: AskRequest) -> StreamingResponse:
    app = request.app
    if body.messageId is None:
        return _events(await _begin(app, body, str(uuid.uuid4())))
    run, answers = str(body.messageId), Answers.of(app)
    async with answers.taking:          # before anything is read from a card or a yes: the first time may have used it up
        return _events(answers.to_its_end(run) or await _kept(request, run) or await _begin(app, body, run))


async def _kept(request: Request, run: str) -> Live | None:
    """The run with this id as it was kept, or None when there is none. One without an answer was stopped or cut off, and is not begun again: what it was doing may have been done."""
    row = await _store(request).run(run)
    if row is None:
        return None
    [whole] = await _whole(request, [row])
    log.info("ask: sent again run=%s answered=%s", run, whole.answer is not None)
    end = ({"type": "error", "code": "cut_off", "text": _CUT_OFF} if whole.answer is None else {"type": "done", **whole.model_dump(mode="json")})
    return Answers.told_again(run, [{"type": "started", "id": run, "threadId": whole.threadId}, end])


async def _begin(app, body: AskRequest, run: str) -> Live:
    if body.projectId is not None:
        await projects.find(app.state.store.pool, body.projectId)       # a 404 or a 409 before the stream begins
    added = await files.ready(app.state.store.pool, body.files)             # a 404 or a 409 as well
    act = None
    if body.picked is not None:
        chosen = await AskStore(app.state.store.pool).pick(str(body.picked.run), body.picked.key)
        if chosen is None:
            raise ConflictError("this was answered already")
        body.question, act = chosen[0], chosen[1]
    elif (typed := await yes.reply(app, str(body.threadId) if body.threadId else None, body.question)) is not None:
        body.question, act = typed.text, typed.act         # a yes or a no after an offer: what the card does, or one line (ask/yes.py)
    question = graph.Question(body.question, str(body.threadId) if body.threadId else None, tuple(body.sources), body.projectId, added, act=act, agent=str(body.agentId) if body.agentId else None, web=body.web, id=run)

    async def work(live: Live) -> None:
        try:
            result = await graph.ask(app, question, live.emit)
            if line := await warm.closer(app, question.id, result):
                live.emit({"type": "closer", "text": line})            # after the answer, as a block of its own (VOX-PSN-006)
        except Exception as exc:  # noqa: BLE001 - the stream has started: the error goes in it
            # The exception's text can carry a prompt or a model's words: only its type is logged or sent.
            code = exc.code if isinstance(exc, ModelFailed) else "project_archived" if isinstance(exc, ConflictError) else "internal_error"
            log.error("ask: failed run=%s error=%s code=%s", live.id, type(exc).__name__, code)
            live.emit({"type": "error", "code": code, "text": _WRONG.get(code, _WRONG_LINE)})
    return Answers.of(app).begin(question.id, work)


_CUT_OFF = "This answer was cut off. The question is kept, so you can ask it again."
_WRONG_LINE = "The answer could not be made. The question is kept, so you can ask it again."
_WRONG = {"unreachable": "The AI on the engine's computer does not answer. The question is kept, so you can ask it again.",
          "not_installed": "The AI model for Ask is not installed on the engine's computer.",
          "timed_out": "The AI took too long to answer. The question is kept, so you can ask it again.",
          "project_archived": "This project is archived. Restore it to go on in it.",
          "not_local": "The AI model for Ask is not on the engine's own computer, and what you keep is not sent to another one."}


@router.get("/runs/{run}/live")
async def read_along(request: Request, run: uuid.UUID) -> StreamingResponse:
    live = Answers.of(request.app).find(str(run))
    if live is None:
        raise NotFoundError("this answer is not being made now")
    return _events(live)


@router.post("/runs/{run}/stop", response_model=Stopped, dependencies=_CHANGES)
async def stop(request: Request, run: uuid.UUID) -> Stopped:
    return Stopped(ok=await Answers.of(request.app).stop(str(run)))


@router.post("/actions/{action}", response_model=ResultCard, dependencies=_CHANGES)
async def decide_action(request: Request, action: uuid.UUID, body: ActionDecision) -> Any:
    """A yes or a no to an action card. What is done is what the engine kept, or what the person changed on the card. The same yes again does nothing and gets the same outcome."""
    return await actions.decide(request.app, str(action), body.decision == "approve", body.changes.model_dump() if body.changes else None)


@router.put("/runs/{run}/card", status_code=204, dependencies=_CHANGES)
async def answer_card(request: Request, run: uuid.UUID, body: CardChange) -> Response:
    store = _store(request)
    kept = await store.run(str(run))
    option = cards.option(kept["card"], body.key) if kept and body.key else None
    if body.key and (option is None or option["act"].get("kind") != "no"):
        raise InvalidRequestError("this option is not a no")
    if not (await store.pick(str(run), body.key) is not None if body.key else await store.dismiss(str(run))):
        raise NotFoundError("there is no open question there")
    return Response(status_code=204)


@router.put("/runs/{run}/feedback", status_code=204, dependencies=_CHANGES)
async def feedback(request: Request, run: uuid.UUID, body: Verdict) -> Response:
    if not await _store(request).feedback(str(run), body.good, body.reasons, body.comment):
        raise NotFoundError("there is no answer with that id")
    return Response(status_code=204)


@router.get("/runs/{run}/sources/{n}", response_model=Opened)
async def open_source(request: Request, run: uuid.UUID, n: int) -> Opened:
    kept = await _store(request).run(str(run))
    found = await opened.opened(request.app, kept, n) if kept else None
    if found is None:
        raise NotFoundError("this answer has no such source")
    return Opened.model_validate(found)


@router.get("/threads/{thread}", response_model=AskThread)
async def one_thread(request: Request, thread: uuid.UUID) -> AskThread:
    runs = await _store(request).thread(str(thread))
    if not runs:
        raise NotFoundError("there is no conversation with that id")
    return AskThread(runs=await _whole(request, runs))


async def _whole(request: Request, runs: list[dict]) -> list[AskRun]:
    """Runs as they are shown: with the cards of their pages, and of a card only what the person may see."""
    known = {p["id"]: p for p in await Pages.for_app(request.app).cards([p for r in runs for p in r["pages"]])}
    return [AskRun.model_validate({**r, "card": cards.shown(r["card"]), "pages": [known[p] for p in r["pages"] if p in known]}) for r in runs]


@router.get("/recent", response_model=RecentList)
async def recent(request: Request) -> RecentList:
    return RecentList.model_validate({"items": await _store(request).recent()})


@router.put("/recent/{kind}/{item}", status_code=204, dependencies=_CHANGES)
async def pin(request: Request, kind: Literal["ask", "search"], item: uuid.UUID, body: Pin) -> Response:
    if not await _store(request).pin(kind, str(item), body.pinned):
        raise NotFoundError("there is no such entry")
    return Response(status_code=204)


@router.delete("/recent/{kind}/{item}", status_code=204, dependencies=_CHANGES)
async def remove(request: Request, kind: Literal["ask", "search"], item: uuid.UUID) -> Response:
    """Gone for good, its answers included, and what Vox proposed from it and nobody answered. An answer that is being made is
    stopped first. Idempotent."""
    store = _store(request)
    if kind == "ask":
        for run in await store.thread(str(item)):
            await Answers.of(request.app).stop(run["id"])
        await Noticed.for_app(request.app).let_go(str(item))
        await Uses.for_app(request.app).forget_session(str(item))
    await store.remove(kind, str(item))
    return Response(status_code=204)


@router.post("/search", response_model=SearchResult, dependencies=_CHANGES)
async def search_places(request: Request, body: SearchRequest) -> SearchResult:
    query = " ".join(body.query.replace("\x00", "").split())
    if not query:
        raise InvalidRequestError("words to search for are needed")
    found = await search.search(request.app, query, body.sources, await files.ready(request.app.state.store.pool, body.files))
    kept = await _store(request).searched(query, sum(len(g["hits"]) or 1 for g in found["groups"]))
    return SearchResult.model_validate({"id": kept, **found})


@router.get("/searches/{item}")
async def one_search(request: Request, item: uuid.UUID) -> dict[str, str]:
    query = await _store(request).search(str(item))
    if query is None:
        raise NotFoundError("there is no such search")
    return {"query": query}
