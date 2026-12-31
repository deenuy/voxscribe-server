"""The steps of one time of Career Scout's work, as a graph whose state is stored after each step (docs/career-scout.md).

    START -> load_profile -> plan -> discover -> dedupe -> fetch_extract (two at a time) -> rank
          -> [too few, and budget left: broaden -> discover, twice at most] -> compose -> verify -> publish -> END

What a step does with a posting is ask/routines/research.py, the same as without this agent: which searches, which boards, each page opened
now, each fact copied by rule. New here are the person's rules and weights, the points, the quote behind each fact, and that a stop in the
middle costs no step twice. A page that fails goes to `dropped` with a code and costs nothing else.

Searches go one after the other, for the search service is shared. Pages and boards are read two at a time. A model is asked once for each page,
one call at a time, and only while nobody is talking (harness/gate.py).
"""
from __future__ import annotations

import asyncio
import logging
import operator
import time
from collections import Counter
from dataclasses import asdict, replace
from datetime import UTC, datetime
from typing import Annotated, TypedDict

from app.local import graph_library
from app.local.agents.models import ModelFailed
from app.local.ask.models import BUSY, Models
from app.local.ask.routines import boards, facts, research, spoken
from app.local.ask.routines import store as s
from app.local.ask.scout import evidence, learning
from app.local.ask.scout import judge as judging
from app.local.ask.scout import profile as p
from app.local.harness import tasks as t
from app.local.harness.gate import Clock
from app.local.harness.tools import Toolbox
from app.local.harness.worker import Context, Fault
from app.local.tools import web_search
from app.local.tools.network import network_decision

log = logging.getLogger("app.local.ask.scout.graph")

AT_ONCE, MOST_ROUNDS, MOST_STEPS = 2, 2, 40
# Of the graph itself: as good as no limit. The library keeps what a finished step made with the same limit with which it begins the next ones,
# so with two at once every posting that was read would be stored only after all that still wait for their turn, and a stop would lose them.
# The limit of two stands in the step (Steps.fetch_extract).
UNLIMITED = 1_000
LAST_S = 20.0                   # kept free at the end for writing
STEPS = ("load_profile", "plan", "discover", "dedupe", "fetch_extract", "rank", "compose", "verify", "publish")
NOT_REACHED = "not_reached"     # nothing was wrong with it: it is looked at the next time


def _sum(a: dict, b: dict) -> dict:
    return dict(Counter(a or {}) + Counter(b or {}))


class ScoutState(TypedDict, total=False):
    run_id: str
    task_id: str
    profile_version: int
    profile: dict
    about: str                                          # what the person told about their work, for the model on this machine
    queries: list[str]
    asked: Annotated[list[str], operator.add]           # searches that were made
    candidates: list[dict]
    extracted: Annotated[list[dict], operator.add]
    dropped: Annotated[list[dict], operator.add]        # {key, why, site}
    counts: Annotated[dict, _sum]
    selected: list[dict]
    output: dict
    round: int
    status: str


def _as_dict(c: research.Candidate) -> dict:
    return {"key": c.key, "url": c.url, "title": c.title, "ref": list(asdict(c.ref).values()) if c.ref else None, "score": c.score}


def _candidate(d: dict) -> research.Candidate:
    return research.Candidate(d["key"], d["url"], d["title"], boards.Ref(*d["ref"]) if d["ref"] else None, d["score"])


def routine_of(inputs: dict) -> s.Routine:
    """The routine as the engine handed it over, with what is looked for this once instead."""
    r, now = inputs["routine"], datetime.now(UTC)
    return s.Routine(id=r["id"], title=r["title"], task=r["task"], searches=tuple(r["searches"]), about=r["about"], days=(), at_minute=0, zone=r["zone"], thread_id="", state=s.ACTIVE, next_number=0,
                     next_at=None, created_at=now, kind=s.RESEARCH, sources=tuple(r["sources"]), template=r["template"], max_items=r["max_items"], delivery=r["delivery"], budget=r["budget"])


class Steps:
    def __init__(self, ctx: Context) -> None:
        self.ctx, self.app, self.inputs = ctx, ctx.app, ctx.task.inputs
        self.r = routine_of(self.inputs)
        self.w, self.models = research.wanted(self.r), Models(ctx.app, feature="scout")
        minutes, addresses = research.limits(self.r)
        self.reader = boards.Reader(min(addresses, ctx.spec.budget.fetches))
        self.reader.opened = int(ctx.task.progress.get("opened", 0))       # taken up after a stop: what was opened before counts too
        ctx.clock = Clock(min(minutes, ctx.spec.budget.minutes))
        self.calls = self.good = self.done = self.of = 0
        self._reads = asyncio.Semaphore(AT_ONCE)
        self.tools = Toolbox(ctx.spec, {"web_search": web_search.search, "read_page": research.examine, "read_board": research.gather, "local_model": self._model})

    async def _model(self, purpose: str, task: str, *, passages: str, timeout_s: float, most: int) -> str:
        """One call, when nobody is talking. Given up and made again when somebody begins."""
        self.calls += 1
        try:
            return await self.ctx.gate.ask(lambda: self.models.ask(purpose, task, passages=passages, timeout_s=timeout_s, most=most), self.ctx.clock)
        except TimeoutError:
            raise ModelFailed(BUSY) from None

    def left(self) -> float:
        return self.ctx.clock.left() - LAST_S

    async def _say(self, step: str, state: ScoutState, **more) -> None:
        """How far it is, for the staff board: codes and counts."""
        await self.ctx.note(step, {"at": STEPS.index(step) + 1, "of": len(STEPS), "round": state.get("round", 0), "found": len(state.get("extracted", [])), "opened": self.reader.opened, **more},
                            state.get("profile_version"))

    # ── the steps ────────────────────────────────────────────────────────────

    async def load_profile(self, state: ScoutState) -> dict:
        now = await p.Profiles.for_app(self.app).first(self.inputs["routine"]["task"], self.inputs["routine"]["searches"])
        await self._say("load_profile", {**state, "profile_version": now.version})
        return {"profile": now.as_dict(), "profile_version": now.version, "about": await p.career_facts(self.app), "round": 0, "status": "running"}

    async def plan(self, state: ScoutState) -> dict:
        await self._say("plan", state)
        return {"queries": research.queries(self.r, int(self.inputs.get("turn", 0)) + state["round"])}

    async def discover(self, state: ScoutState) -> dict:
        """The words that leave are the routine's own searches, which the person sees and can change. Nothing of the profile is in them."""
        await self._say("discover", state)
        if not (await network_decision(self.app)).allowed:
            raise Fault("network_off")                  # the person turned the web off since this was handed over
        counts, first = Counter(), state["round"] == 0
        asked = [q for q in state["queries"] if q not in state.get("asked", [])]
        r = replace(self.r, sources=tuple(dict.fromkeys([*self.r.sources, *await learning.watched(self.app)]))) if first else self.r
        try:
            found = await self.tools["read_board"](r, self.reader, counts, time.monotonic() + max(0.0, self.left()), asked, search=self.tools["web_search"], lists=first)
        except research.RunFailed as exc:
            if first:
                raise Fault(exc.code) from None         # nothing could be looked at: the engine tries this time again later
            found = []                                  # the first round had something, and this one adds nothing
        return {"candidates": [_as_dict(c) for c in found], "asked": asked, "counts": dict(counts)}

    async def dedupe(self, state: ScoutState) -> dict:
        """What was told or looked at before is left out. Then the best first: a posting on a board, its title, and how good its source was."""
        await self._say("dedupe", state)
        seen, met = set(self.inputs.get("seen", ())), {x["key"] for x in (*state.get("extracted", []), *(d for d in state.get("dropped", []) if d["why"] != NOT_REACHED))}
        fresh = [c for c in state["candidates"] if c["key"] not in met]
        new, rate = [c for c in fresh if c["key"] not in seen], await learning.yields(self.app)
        new.sort(key=lambda c: (c["ref"] is None, -c["score"], -rate.get(_site(c), 0.5)))
        self.done, self.of = 0, len(new)
        return {"candidates": new, "counts": {"already_sent": len(fresh) - len(new)}}

    async def fetch_extract(self, state: dict) -> dict:
        """One posting, two at a time. It is stored as soon as it was read."""
        async with self._reads:
            return await self._read(state)

    async def _read(self, state: dict) -> dict:
        """One posting: opened now, left out by rule, or read. Nothing that goes wrong here goes further than this posting."""
        c, prof = _candidate(state["candidate"]), state["profile"]
        base = {"key": c.key, "site": _site(state["candidate"])}
        if self.good >= 2 * self.r.max_items or self.left() < 5 or self.calls >= self.ctx.spec.budget.model_calls:
            late = self.good < 2 * self.r.max_items
            return {"dropped": [{**base, "why": NOT_REACHED}], "counts": {"out_of_time": 1} if late else {}}
        counts: Counter = Counter()
        try:
            x = await self.tools["read_page"](self.app, self.r, self.w, c, self.reader,
                                              lambda page: judging.judge(self.tools["local_model"], self.r, page, self.ctx.spec.rubric, state["about"]), refuse=lambda page: judging.refused(prof, page))
        except boards.Unread:
            why = "unread"
        except boards.Spent:
            why, counts["out_of_fetches"] = NOT_REACHED, 1
        except Exception as exc:  # noqa: BLE001 - one posting is not worth the others
            log.warning("scout: a posting was dropped error=%s", type(exc).__name__)
            why = "unread"
        else:
            why = x.why
        self.done += 1
        await self._say("fetch_extract", state, done=self.done, items=self.of)
        if why:
            if why != NOT_REACHED:
                counts[why] = 1
            return {"dropped": [{**base, "why": why}], "counts": dict(counts)}
        self.good += 1
        fields, company = x.item["fields"], x.item["fields"]["company"]
        if not evidence.quote("builds", fields["builds"], x.source, company):         # what the model read is the applicant's work, or stands in no one sentence: the company's own words, then
            fields["builds"] = x.page["about"] or facts.builds(x.page["text"])
            fields["line"] = research.line_of(fields, self.w)
        counts.update(figures=x.figures, figures_taken_back=x.taken_back, judged_by_rule=int(x.by_rule))
        had = judging.features(prof, self.w, x.item["title"], fields, x.judged, x.page["posted_at"], datetime.now(UTC), x.source)
        if x.judged.get("reason"):
            x.item["fields"]["reason"] = x.judged["reason"]
        return {"counts": dict(counts), "extracted": [{**x.item, "quotes": evidence.quotes(fields, x.source, company), "features": had, "score": judging.points(had, prof["weights"]),
                                                       "old": x.old, "openedAt": datetime.now(UTC).isoformat(), "site": base["site"]}]}

    async def rank(self, state: ScoutState) -> dict:
        await self._say("rank", state)
        best: list[dict] = []
        # Of one job on two sites the one on its own board stays, for that board says first when it is closed.
        for x in sorted({x["key"]: x for x in state.get("extracted", [])}.values(), key=lambda x: (x["site"] == "web", -x["score"], x["key"])):
            if not any(judging.twins(x, y) for y in best):
                best.append(x)
        best.sort(key=lambda x: (-x["score"], x["key"]))
        return {"selected": best[:self.r.max_items]}

    async def broaden(self, state: ScoutState) -> dict:
        """The same searches in other places: the other boards, and the web in another order. What the person ruled out stays ruled out."""
        turn = state["round"] + 1
        return {"round": turn, "queries": research.queries(self.r, int(self.inputs.get("turn", 0)) + turn)}

    def _written(self, state: ScoutState, items: list[dict]) -> research.Looked:
        counts = Counter(state.get("counts") or {})
        counts["opened"] = self.reader.opened
        counts["for_next_time"] = len(state.get("extracted", [])) - len(items)
        counts["looked_at"] = len(state.get("extracted", [])) + sum(counts[k] for k in research.LEFT_OUT)
        for k in ("out_of_time", "out_of_fetches"):
            counts[k] = min(1, counts[k])
        return research.compose(self.r, items, counts, datetime.now(UTC), old=sum(x["old"] for x in items), opened_at={x["key"]: datetime.fromisoformat(x["openedAt"]) for x in items}, order="the best first")

    async def compose(self, state: ScoutState) -> dict:
        await self._say("compose", state)
        return {"output": _output(self._written(state, state["selected"]))}

    async def verify(self, state: ScoutState) -> dict:
        """Every fact that is told has its sentence, and every link was opened in this time. What has not is taken back, and it is written anew."""
        await self._say("verify", state)
        items, back = [], 0
        for x in state["selected"]:
            if gone := evidence.unsupported(x):
                back += len(gone)
                fields = {**x["fields"], **{name: f"{name} {facts.NOT_STATED}" for name in gone}}
                x = {**x, "fields": {**fields, "line": research.line_of(fields, self.w)}}
            if x["url"].startswith("https://") or x["url"].startswith("http://"):
                items.append(x)
        done = _output(self._written(state, items))
        return {"selected": items, "output": {**done, "counts": {**done["counts"], "claims_taken_back": back}}}

    async def publish(self, state: ScoutState) -> dict:
        """The result as it is handed in. It is told by the engine and never from here."""
        await self._say("publish", state)
        counts = state["output"]["counts"]
        cut = counts.get("out_of_time") or counts.get("out_of_fetches")
        return {"status": t.EMPTY if not state["selected"] else t.PARTIAL if cut else t.OK}

    # ── what follows what ────────────────────────────────────────────────────

    def after_dedupe(self, state: ScoutState):
        if not state["candidates"]:
            return "rank"
        with_it = {k: state.get(k) for k in ("profile", "profile_version", "about", "round")}
        return [graph_library.Send("fetch_extract", {**with_it, "candidate": c}) for c in state["candidates"]]

    def after_rank(self, state: ScoutState) -> str:
        enough = len(state["selected"]) >= self.r.max_items or state["round"] >= MOST_ROUNDS
        return "compose" if enough or self.left() < 60 or self.reader.opened >= self.reader.most else "broaden"

    def build(self, saver):
        g = graph_library.StateGraph(ScoutState)
        net = graph_library.RetryPolicy(max_attempts=2, retry_on=(ConnectionError, TimeoutError))
        for name in ("load_profile", "plan", "dedupe", "rank", "broaden", "compose", "verify", "publish", "fetch_extract"):
            g.add_node(name, getattr(self, name))
        g.add_node("discover", self.discover, retry_policy=net)
        for a, b in ((graph_library.START, "load_profile"), ("load_profile", "plan"), ("plan", "discover"), ("discover", "dedupe"), ("fetch_extract", "rank"), ("broaden", "discover"), ("compose", "verify"),
                     ("verify", "publish"), ("publish", graph_library.END)):
            g.add_edge(a, b)
        g.add_conditional_edges("dedupe", self.after_dedupe, ["fetch_extract", "rank"])
        g.add_conditional_edges("rank", self.after_rank, ["broaden", "compose"])
        return g.compile(checkpointer=saver)


def _site(c: dict) -> str:
    return c["ref"][0] if c["ref"] else "web"


def _output(done: research.Looked) -> dict:
    return {"summary": done.summary, "counts": done.counts}


async def _nobody(_event: dict) -> None:
    return None


async def do(ctx: Context) -> t.AgentResult:
    """One piece of work, from its beginning or from the last step that was stored."""
    steps, saver = Steps(ctx), graph_library.Checkpoints(ctx.app.state.store.pool, "agent")
    graph = steps.build(saver)
    began, _ = await graph_library.known(graph, ctx.task.id)
    start = None if began else {"run_id": ctx.task.id, "task_id": ctx.task.id}
    state, _ = await graph_library.run(graph, start, thread=ctx.task.id, max_steps=MOST_STEPS, at_once=UNLIMITED, heard=_nobody)
    if "output" not in state:
        await saver.adelete_thread(ctx.task.id)         # the stored steps lead nowhere: they save time and are no condition
        raise Fault("no_result", again=True)
    items, word = state["selected"], str(steps.r.delivery.get("item_word") or "roles")
    marks = [x["key"] for x in (*(d for d in state.get("dropped", []) if d["why"] not in (NOT_REACHED, "unread")), *items)]
    sources = Counter(x["site"] for x in (*state.get("extracted", []), *(d for d in state.get("dropped", []) if d["why"] != NOT_REACHED)))
    await saver.adelete_thread(ctx.task.id)
    log.info("scout: worked id=%s rounds=%d opened=%d calls=%d kept=%d told=%d made_way=%d", ctx.task.id, state["round"], steps.reader.opened, steps.calls, len(state.get("extracted", [])), len(items), ctx.gate.made_way)
    return t.AgentResult(ctx.task.id, ctx.spec.id, state["status"], state["output"]["summary"], tuple({k: v for k, v in x.items() if k not in ("old",)} for x in items),
                         f"{ctx.spec.name} found {spoken.counted(len(items), word)}." if items else "", f"agent_tasks:{ctx.task.id}",
                         {"counts": {**state["output"]["counts"], "rounds": state["round"], "model_calls": steps.calls}, "marks": marks, "sources": dict(sources), "profile_version": state["profile_version"]})
