"""One work at a time, beside everything else (VOX-WRK-002): begin, stop, go on, wait for a person, and go on after a restart.

The row says how it stands, and the checkpoints hold what it made (graph_library.py Checkpoints). A work that was under way when the engine stopped is still
`running` in its row, and `Keeper` takes it up after the last step that was stored. In the personal product only.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta

from app.local import events, graph_library, tenancy
from app.local.ask.skills.format import Skill, parse
from app.local.ask.store import AskStore
from app.local.ask.work import graphs, kinds, quality
from app.local.ask.work import store as s
from app.local.ask.work.desk import Desk, MadeWay, WorkFailed
from app.local.ask.work.recipes import launch, report, spec
from app.local.ask.work.recipes import skill as skills
from app.local.observability import trace as traces
from app.local.outbox import store as o
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.ask.work.lane")

CHANGED = "work.changed"
INTENT = "work"
MOST_TRIES = 3                      # one that ended the engine so often is not taken up by itself again
MOST_STEPS, AT_ONCE = 140, 6        # of a graph, and of its steps side by side
SHOWN_FOR = timedelta(days=3)
WAITS_FOR = timedelta(days=14)      # for a choice. After that the pages stay, and a choice begins the next work anew from them
_WRONG = "Something went wrong on my side. What was done until then is kept, so I can go on from there."
_GRAPHS = {kinds.IDEAS: graphs.founder, kinds.PRD: graphs.founder, kinds.PROTOTYPE: graphs.founder, kinds.REPORT: report.graph, kinds.SPEC: spec.graph, kinds.LAUNCH: launch.graph, kinds.SKILL: skills.graph}


def _labels(kind: str, *, known: bool) -> list[str]:
    of = graphs.LABELS
    if kind == kinds.IDEAS:
        return of["ideas"]
    if kind == kinds.PRD:
        return [*([] if known else of["found"]), *of["prd"], *of["screens"]]
    if kind == kinds.PROTOTYPE:
        return [*([] if known else [*of["found"], *of["only_screens"]]), *of["screens"]]
    return {kinds.REPORT: report.LABELS, kinds.SPEC: spec.LABELS, kinds.LAUNCH: launch.LABELS}[kind]


def _rows(labels: list[str]) -> list[dict]:
    return [{"text": x, "state": "next", "ms": None} for x in labels]


def _tell(w: s.Work, state: str) -> None:
    events.publish(CHANGED, {"workId": w.id, "threadId": w.thread_id, "state": state})


class Lane:
    """One for the engine (`app.state.work_lane`)."""

    def __init__(self, app) -> None:
        self._app = app
        self._tasks: dict[str | None, asyncio.Task] = {}
        self._now: dict[str | None, tuple[str, asyncio.Task]] = {}
        self._called: set[str | None] = set()       # woken while it was just finding that nothing waits

    @classmethod
    def of(cls, app) -> Lane:
        found = getattr(app.state, "work_lane", None)
        if found is None:
            found = app.state.work_lane = cls(app)
        return found

    async def add(self, w: s.Work) -> None:
        await s.Store.for_app(self._app).let_go(WAITS_FOR)
        await s.Store.for_app(self._app).add(w)
        _tell(w, s.WAITING)
        self.wake()
        log.info("work: added id=%s kind=%s", w.id, w.kind)

    def wake(self) -> None:
        """In the caller's tenant: see to what waits."""
        tenant = tenancy.current_tenant()
        self._called.add(tenant)
        if (task := self._tasks.get(tenant)) is None or task.done():
            self._tasks[tenant] = asyncio.create_task(self._go(tenant), name="work-lane")

    def busy(self) -> bool:
        return tenancy.current_tenant() in self._now

    async def stop(self, work: str) -> bool:
        store = s.Store.for_app(self._app)
        w = await store.get(work)
        if w is None or not await store.end(w, s.STOPPED):
            return False
        now = self._now.get(tenancy.current_tenant())
        if now is not None and now[0] == work:
            now[1].cancel()
            await asyncio.wait([now[1]])
        _tell(w, s.STOPPED)
        return True

    async def again(self, work: str) -> bool:
        if not await s.Store.for_app(self._app).again(work):
            return False
        w = await s.Store.for_app(self._app).get(work)
        _tell(w, s.WAITING)
        self.wake()
        return True

    async def leave(self, work: str) -> bool:
        """The choice that it waits for is not made: it is done with the pages it has."""
        store = s.Store.for_app(self._app)
        if not await store.leave(work):
            return False
        _tell(await store.get(work), s.DONE)
        return True

    async def answer(self, work: str, answer: dict, kind: str, title: str, run: str, labels: list[str] | None = None) -> bool:
        """A person's choice, for a work that waits for it. False: it does not wait any more."""
        store = s.Store.for_app(self._app)
        if not await store.answered(work, answer, kind, title, run, _rows(labels or _labels(kind, known=True))):
            return False
        _tell(await store.get(work), s.WAITING)
        self.wake()
        return True

    async def forget(self, tenant: str | None) -> None:
        """Nothing of this tenant goes on. Their rows are deleted after this, and nothing may write one again."""
        tasks = [t for t in (self._tasks.pop(tenant, None), self._now.pop(tenant, ("", None))[1]) if t is not None]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        """What is under way stays `running` in its row, and goes on at the next start."""
        tasks = [*self._tasks.values(), *(t for _, t in self._now.values())]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _go(self, tenant: str | None) -> None:
        store = s.Store.for_app(self._app)
        while True:
            self._called.discard(tenant)
            if not (waiting := await store.open()):
                if tenant in self._called:
                    continue
                return
            w = waiting[0]
            task = asyncio.create_task(self._one(w))
            self._now[tenant] = (w.id, task)
            try:
                await asyncio.wait([task])
            except asyncio.CancelledError:
                task.cancel()
                raise
            finally:
                self._now.pop(tenant, None)

    async def _one(self, w: s.Work) -> None:
        store = s.Store.for_app(self._app)
        if not await store.begin(w.id):
            return
        if w.tries >= MOST_TRIES:
            await store.end(w, s.FAILED, _WRONG)
            return _tell(w, s.FAILED)
        w.state = s.RUNNING
        _tell(w, s.RUNNING)
        began = time.monotonic()
        try:
            async with traces.job(self._app, "work", of=w.id):
                await self._work(store, w)
        except asyncio.CancelledError:
            raise
        except MadeWay:
            log.info("work: waits for people id=%s kind=%s", w.id, w.kind)
            await store.later(w)
            _tell(w, s.WAITING)
        except Exception as exc:  # noqa: BLE001 - its row says that it failed, and the next one goes on
            reason = exc.reason if isinstance(exc, WorkFailed) else _WRONG
            log.log(logging.WARNING if isinstance(exc, WorkFailed) else logging.ERROR, "work: failed id=%s kind=%s at=%s error=%s", w.id, w.kind, next((n for n, x in enumerate(w.steps) if x["state"] == "now"), None), type(exc).__name__)
            for step in w.steps:
                step["state"] = "failed" if step["state"] == "now" else step["state"]
            if await store.end(w, s.FAILED, reason):
                _tell(w, s.FAILED)
        else:
            log.info("work: %s id=%s kind=%s seconds=%d", w.state, w.id, w.kind, time.monotonic() - began)

    async def _work(self, store: s.Store, w: s.Work) -> None:
        saver = graph_library.Checkpoints(self._app.state.store.pool)
        # A step says what it does through the graph's own stream, so that it is heard in its order and also from the graph inside.
        desk = await Desk(self._app, w, say=lambda e: graph_library.get_stream_writer()(e)).ready()
        graph = _GRAPHS[w.kind](desk, saver)
        clock = {"at": time.monotonic(), "text": ""}

        async def heard(event: dict) -> None:
            if words := event.get("note"):
                w.notes = [*w.notes, words][-8:]
            elif (words := event.get("doing")) and words != clock["text"]:
                now = time.monotonic()
                for row in w.steps:
                    if row["state"] == "now":
                        row |= {"state": "done", "ms": (row["ms"] or 0) + int((now - clock["at"]) * 1000)}
                    if row["text"] == words:
                        row["state"] = "now"
                clock.update(at=now, text=words)
                w.doing = words
            await store.show(w)
            _tell(w, s.RUNNING)

        known, waits = await graph_library.known(graph, w.id)
        # The choice is given only while the graph waits for it. When the engine stopped after that, it goes on behind it, and the choice is not taken for the answer to a later question.
        start = graph_library.Command(resume=w.answer) if w.answer is not None and waits else None if known else await _begin_with(self._app, w)
        state, asked = await graph_library.run(graph, start, thread=w.id, max_steps=MOST_STEPS, at_once=AT_ONCE, heard=heard)
        if "pages" not in state:
            # It was stopped in a moment after which the stored steps lead nowhere. They save time and are no condition, so it begins again from what was asked for.
            log.warning("work: the stored steps lead nowhere id=%s kind=%s known=%s steps=%d", w.id, w.kind, known, len(state))
            await saver.adelete_thread(w.id)
            state, asked = await graph_library.run(graph, await _begin_with(self._app, w), thread=w.id, max_steps=MOST_STEPS, at_once=AT_ONCE, heard=heard)
        for row in w.steps:
            row["state"] = "done"
        pages, ending = [{"sources": [], "checks": {}, "data": {}, "related": []} | p for p in state["pages"]], state["ending"]
        found = quality.measure(pages)
        if weak := [n for n, (value, _) in found.items() if value < 1]:
            log.warning("work: measured below 100 percent id=%s kind=%s in=%s", w.id, w.kind, ",".join(weak))
        for p in pages:
            p["checks"] |= {"measured": {n: value for n, (value, _) in found.items()}}
            await store.put(p, w)
        await self._bring(w, ending, [p["id"] for p in pages])
        await store.end(w, s.ASKING if asked else s.DONE)
        if not asked:
            await saver.adelete_thread(w.id)
        await self._notify(w, pages)
        _tell(w, w.state)

    async def _bring(self, w: s.Work, ending: dict, ids: list[str]) -> None:
        """Into the conversation it was asked for in, as an answer of its own."""
        asked, run = AskStore(self._app.state.store.pool), str(uuid.uuid5(uuid.UUID(w.id), f"ending {w.begun_by}"))
        if await asked.run(run) is not None:            # the engine stopped between the two, and this is the second time
            return
        await asked.begin(run, _ended(w), w.thread_id, ())
        await asked.save(run, {"answer": ending["text"], "sources": [], "steps": [], "checks": {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": True}, "gaps": [], "notices": [], "ms": 0}, "")
        await asked.way(run, INTENT, "")
        await asked.brings(run, ids)
        if ending.get("card"):
            await asked.put_card(run, ending["card"])

    async def _notify(self, w: s.Work, pages: list[dict]) -> None:
        now, box = datetime.now(UTC), o.Outbox.for_app(self._app)
        notice, new = await box.put(key=f"work:{w.id}:{w.begun_by}", kind=o.WORK, ref=pages[0]["id"], now=now, about_at=now, until_at=now + SHOWN_FOR, text=f"Ready: {pages[0]['title']}")
        if new and notice is not None:
            await box.ask_banner(notice, now)


def _ended(w: s.Work) -> str:
    if w.kind == kinds.SKILL:
        return parse(w.source["body"]).title
    return {kinds.IDEAS: "Your ideas report", kinds.REPORT: "Your report", kinds.PRD: "Requirements and prototype", kinds.PROTOTYPE: "Your prototype", kinds.SPEC: "Your build plan", kinds.LAUNCH: "Your launch kit"}[w.kind]


async def _begin_with(app, w: s.Work) -> dict:
    """The state that a graph begins with: what was asked for, the idea that was chosen on a page with its sources, and what was made in this conversation."""
    store = s.Store.for_app(app)
    made = {"request": w.request, "about": w.about, "begin": w.kind, "origin": w.source.get("page"), "loops": 0,
            "before": [{"id": p["id"], "title": p["title"], "summary": p["summary"]} for p in await store.in_thread(w.thread_id)][:5]}
    page = await store.page(w.source["page"]) if w.source.get("page") else None
    if page is not None:
        data = page["data"]
        chosen = data.get("ideas") or ([data["idea"]] if data.get("idea") else [])
        if chosen:
            made |= {"idea": chosen[min(w.source.get("pick", 0), len(chosen) - 1)], "sources": data.get("sources", []), "claims": data.get("claims", {})}
        if w.kind == kinds.PROTOTYPE and data.get("people"):
            made |= {"people": data["people"], "stories": data["stories"], "prd_id": w.source["page"]}
        made["before"] = [{"id": w.source["page"], "title": page["title"], "summary": page["summary"]}, *(p for p in made["before"] if p["id"] != w.source["page"])]
    return made


# ── for Ask ──────────────────────────────────────────────────────────────────


async def begin(app, act: dict | None, request: str, about: str, thread: str, run: str) -> tuple[str, str] | None:
    """(what is said, the work), or None: this asks for no such work. `act`: of the option that was pressed."""
    act, lane, store = act or {}, Lane.of(app), s.Store.for_app(app)
    if product_mode(app) != "personal":
        return None
    if act.get("resume"):
        return await _answer(app, act["resume"], act["answer"], run)
    if not act and kinds.changes(request) and (w := await store.asks_in(thread)) is not None and w.kind in (kinds.PRD, kinds.SKILL):
        return await _answer(app, w.id, {"change": request}, run)
    kind = act.get("recipe") or kinds.of(request) or (kinds.REPORT if act else None)
    if kind is None:
        return None
    source = {k: act[k] for k in ("page", "pick") if k in act}
    if not source and kind in (kinds.PRD, kinds.PROTOTYPE, kinds.SPEC, kinds.LAUNCH):
        source = await _named(app, thread, request, kind)
    w = s.Work(id=str(uuid.uuid4()), thread_id=thread, kind=kind, title="", request=request, about=about, begun_by=run, source=source)
    idea = (await _begin_with(app, w)).get("idea") if source else None
    name = (idea or {}).get("name", "")
    w.title, w.steps = kinds.title(kind, name), _rows(_labels(kind, known=idea is not None))
    said = kinds.begins(kind, name, waits=lane.busy())
    await lane.add(w)
    return said, w.id


async def begin_skill(app, skill: Skill, text: str, on: str, about: str, thread: str, run: str, files: tuple[str, ...] = (), texts: Sequence[dict] = (), *, web: bool = True, manner: str = "") -> tuple[str, str]:
    """Work as this skill says. It goes with the work as it stands now."""
    lane = Lane.of(app)
    w = s.Work(id=str(uuid.uuid4()), thread_id=thread, kind=kinds.SKILL, title=skill.title, request=on, about=about, begun_by=run, source={"skill": skill.name, "body": text, "files": list(files), "texts": list(texts), "web": web, "manner": manner}, steps=_rows(skills.labels(skill)))
    said = kinds.begins_skill(skill.title, web=web and skill.research != "none", parts=len(skill.parts), prototype=skill.prototype, minutes=skill.minutes, waits=lane.busy())
    await lane.add(w)
    return said, w.id


async def _answer(app, work: str, answer: dict, run: str) -> tuple[str, str]:
    """The person's choice goes to the work that waits for it. One that does not wait any more is begun anew from the same page."""
    store = s.Store.for_app(app)
    w, page = await store.get(work), next(iter(await store.of_work(work)), None)
    name = ""
    if page is not None:
        found = page["data"].get("ideas") or [page["data"].get("idea") or {}]
        name = found[min(answer.get("pick", 0), len(found) - 1)].get("name", "")
    if w is not None and w.kind == kinds.SKILL:
        skill = parse(w.source["body"])
        if await Lane.of(app).answer(work, answer, w.kind, w.title, run, skills.labels(skill, known=True)):
            return f"I'm changing that{f' for {name}' if name else ''}. I write the parts and draw the screens again, so that they agree, and the same pages get the new version. What I found on the web I keep.", work
    if w is not None and await Lane.of(app).answer(work, answer, kinds.PRD, kinds.title(kinds.PRD, name), run):
        said = kinds.begins(kinds.PRD, name, waits=False) if "pick" in answer else f"I'm changing that in the requirements{f' for {name}' if name else ''}, and draw the screens again so that both agree. It takes about ten minutes, and the new version takes the place of the old one."
        return said, work
    if page is None:
        return "That report is not there any more, so I cannot go on from it. Ask me for the ideas again.", ""
    act = {"recipe": kinds.PRD, "page": page["id"], **({"pick": answer["pick"]} if "pick" in answer else {})}
    return await begin(app, act, answer.get("change") or f"Write the requirements for {name}", w.about if w else "", w.thread_id if w else page["thread_id"], run)


async def _named(app, thread: str, request: str, kind: str) -> dict:
    """The idea of an earlier page of this conversation that the request names, or the one that was chosen there: "now the launch kit"."""
    known = await s.Store.for_app(app).in_thread(thread)
    for p in known:
        found = p["data"].get("ideas") or ([p["data"]["idea"]] if p["data"].get("idea") else [])
        for n, i in enumerate(found):
            if i["name"].casefold() in request.casefold():
                return {"page": p["id"], "pick": n}
    chosen = next((p for p in known if p["data"].get("idea")), None)
    return {"page": chosen["id"]} if chosen and kind != kinds.SPEC else {}


class Keeper:
    """Once for each tenant after a start: what was under way goes on (AlsoDue)."""

    def __init__(self, app) -> None:
        self._app, self._done = app, set()

    async def next_at(self) -> datetime | None:
        return None

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        if (tenant := tenancy.current_tenant()) in self._done or product_mode(self._app) != "personal":
            return None
        self._done.add(tenant)
        return self._take_up

    async def _take_up(self) -> None:
        await s.Store.for_app(self._app).let_go(WAITS_FOR)
        if left := await s.Store.for_app(self._app).open():
            log.info("work: taken up after a start count=%d", len(left))
            Lane.of(self._app).wake()

