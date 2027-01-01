"""The research agent, as a LangGraph state machine.

    plan -> act -> reflect -> write -> verify -> (saved and shown) -> suggest
             ^________|         ^________|
          (at most 2 extra rounds)  (at most 1 revision)

The answer is saved as soon as it is checked. Follow-up questions come after that, so a reader who leaves, or a model
that fails, costs only the suggestions. The path is fixed and only the content of each step is up to the model. That
keeps cost bounded and lets every step be tested alone.

Copied from Bookhound's agent/graph.py (Apache License 2.0, see app/local/ask/__init__.py). Here the library is reached
only through app/local/graph_library.py, with no checkpointer and no hosted tracing; the steps say what they do through
a function of ours; and the models have what is left of the time.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from app.local import about_me, answer_blocks, assembled, companion, dashes, epoch, graph_library
from app.local.ask import (
    aims,
    cards,
    clock,
    files,
    general,
    helper,
    nearby,
    nodes,
    outward,
    person,
    remember,
    rules,
    scout,
    seeks,
    warm,
    weather,
    web,
    yes,
)
from app.local.ask import project as projects
from app.local.ask.answer import build as shape
from app.local.ask.claims import split_claims
from app.local.ask.models import Models
from app.local.ask.nodes import MAX_SECONDS, Desk, sources_of
from app.local.ask.personal.store import Agents
from app.local.ask.reasons import Notice
from app.local.ask.routines import propose, service
from app.local.ask.state import State
from app.local.ask.store import TYPED, AskStore
from app.local.ask.survey import Source, Survey, named_own, survey
from app.local.ask.tools import TOOLS
from app.local.ask.tools.base import Look
from app.local.checkins import quiet
from app.local.context import device_zone, zone
from app.local.graph_library import STOP
from app.local.memory_store import forgetting, profile, uses
from app.local.moods import service as moods
from app.local.observability import trace as traces
from app.local.personal_style import store as personal_style
from app.local.places import kept as google_kept
from app.local.places import maps, where
from app.local.places import service as places
from app.local.responsibilities.dialog import WatchDialog
from app.local.tools import builtin, listing
from app.local.voice import replying
from app.local.voice.adapters.gate_policy import passes
from app.local.week import chat as week_chat

REFUSED = "I can't help with that."
# For an answer from sources, unless the person asked for long ones: it is read in a small window.
SHORT = ("\nKeep it short: the answer itself first, in one or two sentences of everyday words. Then, only when it helps, at most four points, each on a line of its own that begins with \"- \" and has at most 15 words. "
         "No more than 90 words in all. Leave out what the passages do not say about, and never speak of the passages.")
FORGOTTEN_MEANWHILE = "Something was forgotten while I was answering, so I left this answer. Ask me again, and I'll answer without it."
BLOCKS = "blocks"           # Config.answer_mode; the other one is "prose"
_DOING = {aims.GOAL: "Thinking about how to help", aims.DRAFT: "Writing a first version", aims.ROUTINE: "Working out what to look for", aims.WORK: "Getting ready", aims.ACTION: "Getting it ready for your yes", aims.RESEARCH: "Choosing what to search for", aims.TALK: "Thinking"}
MAX_ROUNDS = 2      # extra research rounds after the first
MAX_REVISIONS = 1
MAX_STEPS = 20
REVISE_S = 45       # with less than this left a second draft would not be finished and checked
log = logging.getLogger("app.local.ask")

EDGES = {"plan": ("act",), "act": ("reflect", "write"), "reflect": ("act", "write"), "write": ("verify",),
         "verify": ("write", "suggest"), "suggest": ()}


def _late(s: State) -> bool:
    return time.monotonic() - s["started"] > MAX_SECONDS - nodes.WRITE_S - nodes.CHECK_S


def after_act(s: State) -> str:
    judged = len({*s["judged"], *s["dry"]}) >= len(s["parts"])      # every part was looked at, and searched for once more where it had to be
    enough = judged or s["simple"] and any(e.get("beside") != person.MARK for e in s["evidence"])
    # With no place free a search could find nothing that is used, so it is not asked what is missing either.
    return "write" if enough or s.get("fixed") is not None or s["rounds"] > MAX_ROUNDS or nodes.free(s) < 1 or _late(s) else "reflect"


def after_reflect(s: State) -> str:
    return "act" if s["calls"] and s["rounds"] <= MAX_ROUNDS and not _late(s) else "write"


def after_verify(s: State, *, offline: bool, alone: bool = False) -> str:
    """Asked twice for each check, by the graph and by the step that saves, so it reads the time of the check and never the clock."""
    c, late = s["checks"], s["checked"] - s["started"] > MAX_SECONDS - REVISE_S
    if c["unsupported"] and s["revisions"] <= MAX_REVISIONS and not offline and not late and not s.get("cut"):
        return "write"
    # Late or not, the answer is on the screen by now, so the suggestions keep nobody waiting.
    return "suggest" if c["answered"] and not offline and not s.get("rule") and not alone else STOP


def build(desk: Desk, save: Callable):
    """The graph for one question. `save(state)` is called once, as soon as the answer is checked."""
    offline = desk.models.offline

    def after(s: State) -> str:
        at = s.get("at")
        if at is None:
            return "plan"
        return {"plan": lambda _: "act", "act": after_act, "reflect": after_reflect, "write": lambda _: "verify",
                "verify": lambda s: after_verify(s, offline=offline, alone=desk.look.routine is not None), "suggest": lambda _: STOP}[at](s)

    def bound(name: str):
        step = nodes.traced(name, nodes.STEPS[name])

        async def node(s: State) -> State:
            changed = await step(desk, s)
            if name == "verify" and after_verify({**s, **changed}, offline=offline) != "write":
                await save({**s, **changed})
            return changed
        return node

    return graph_library.compiled(State, {name: bound(name) for name in EDGES}, EDGES, after)


@dataclass(frozen=True)
class Question:
    text: str
    thread: str | None = None           # a conversation it goes on with
    sources: tuple[str, ...] = ()       # what the person narrowed to; empty: everything that is connected
    project: str | None = None          # the project it is asked in
    files: tuple[str, ...] = ()         # sources that were added to it: looked in first (files.py)
    act: dict | None = None             # what the option does that was pressed (cards.py), read from its row
    routine: object | None = None       # the routine it is for (app/local/ask/routines/)
    seen: frozenset[str] = frozenset()  # pages it showed before
    agent: str | None = None            # the personal agent that a new chat is begun with. One that goes on keeps its own
    web: bool = True                    # False: the person turned the web off
    modality: str = TYPED               # "voice": asked in a spoken conversation, and kept as a turn of it (app/local/turns/one.py)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))


def _with_blocks(app) -> bool:
    return getattr(app.state.settings, "answer_mode", BLOCKS) == BLOCKS


def _shown(app, question: Question, state: State, desk: Desk, to_web: bool, now: datetime) -> dict:
    """The blocks of the answer, or none: then its text is shown. A fault here costs the look of an answer and never the answer."""
    nothing = {"blocks": [], "followUps": []}
    if to_web or question.routine is not None or not _with_blocks(app):
        return nothing
    try:
        made = shape.blocks(question=question.text, answer=state["answer"], evidence=state["evidence"], checks=state["checks"], notices=list(desk.notices.values()), now=now)
        return {"blocks": answer_blocks.dumped(made), "followUps": [f.model_dump() for f in shape.follow_ups(question.text, state["evidence"], state["checks"])]}
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("ask: the blocks could not be made error=%s", type(exc).__name__)
        return nothing


def only_a_list(question: Question) -> Survey | None:
    """For a question that one list answers whole, only that tool matters. Its own call says whether it can be used, and
    nothing else is asked how it does. Held to its project a question looks at no list of the person's."""
    if projects.ONLY in question.sources or question.files or rules.day(question.text):
        return None
    wanted = rules.lists(question.text) or rules.records(question.text)
    if wanted is None or not wanted.whole:
        return None
    source = TOOLS[wanted.call.tool].source
    known = next((t for t in builtin.TOOLS.values() if t.id == source), None)
    return None if known is None or question.sources and source not in question.sources else Survey((Source(source, known.name, listing.READY),))


async def ask(app, question: Question, emit: Callable[[dict], None] = lambda _: None, *, models: Models | None = None) -> dict:
    """Runs the graph, streams progress through `emit`, stores the run and returns it."""
    if question.act is not None and question.act.get("kind") == propose.NOW:
        return await service.run_now(app, question.act["id"], emit, question)
    if question.act is not None and question.act.get("kind") == yes.SAY:
        return await yes.say(app, question, emit)
    if (theirs := await scout.asked(app, question, emit)) is not None:         # about roles, with Career Scout switched on. Anything wrong there is None
        return theirs
    store, start, steps, result = AskStore(app.state.store.pool), time.monotonic(), [], {}
    rid = question.id
    thread, inside, whose = await store.begin(rid, question.text, question.thread, (*question.sources, *(files.MARK + f for f in question.files)), question.project,
                                       routine=question.routine.id if question.routine else None, agent=question.agent, modality=question.modality)
    agent = await Agents.for_app(app).get(whose) if whose else None
    project = await projects.find(app.state.store.pool, inside) if inside else None
    emit({"type": "started", "id": rid, "threadId": thread})
    if question.routine is None and question.act is None:
        replying.wrote()                # a summary of something else waits until this conversation is over
    chosen = bool(question.sources or question.files)      # where to look was said for this question
    async with traces.job(app, "ask", of=rid):
        now = datetime.now(UTC).astimezone(zone(device_zone(app.state.settings)))
        # What the person asks to have remembered or forgotten is done first, by rule. The rest is the question.
        by_itself = question.act is not None or question.routine is not None       # words of ours, not a message of theirs
        asks, kept = (question.text, []) if by_itself else await remember.first(app, project, thread, question.text)
        await epoch.settled()
        at_epoch = epoch.now()          # after what this question itself had forgotten
        look = Look(app, asks or question.text, thread, now, only=frozenset(question.sources), project=project, files=question.files, routine=question.routine, seen=question.seen,
                    names=await web.names_of(app))
        waiting: list[dict] = []        # steps that come after the answer was stored
        words: list[str] = []           # what was shown of the answer as it was written
        first_ms: list[int] = []    # when the first of them was shown, in milliseconds after the question

        def say(event: dict) -> None:
            if event["type"] == "step":
                event = {**event, "ms": int((time.monotonic() - start) * 1000)}
                if event.get("questions"):
                    event["questions"] = [dashes.plain(q) for q in event["questions"]]
                (waiting if result else steps).append(event)
            if event["type"] == "token":
                event = {**event, "text": dashes.plain(event["text"])}
                if not words:
                    first_ms.append(int((time.monotonic() - start) * 1000))
                words.append(event["text"])
            if event["type"] != "token" or epoch.now() == at_epoch:        # what was forgotten meanwhile is in those words
                emit(event)

        for done in kept:
            say({"type": "step", "name": "remember", "text": done.line})
        # What Vox does by itself is told from rows, by rule (VOX-WCH-007): no model and no search.
        on_map = None                   # an answer from Google Maps, of which only the ids are kept
        week_blocks: list[dict] = []    # the week in chat: a markdown block made by code (VOX-ANS-008)
        by_rule = bool(asks) and not by_itself and not (about_me.on(app) and project is None and about_me.kind_of(asks))        # a question about themselves has a way of its own (about_me.py)
        told = await WatchDialog.of(app).handle(asks, session_id=f"ask:{thread}", turn_id=rid) if by_rule else None
        if told is None and by_rule:
            told = clock.told(asks, now)
            told = None if told is None else [told]
            if told is None and (found := await where.told(app, asks, f"ask:{thread}")) is not None:       # the way somewhere, or a place they saved
                on_map, told = found if found.block is not None else None, [found.text]
            for kept_ready in () if told is not None else (moods.typed, quiet.typed, about_me.eased, weather.typed, *helper.BY_RULE):      # "work mode", "back to auto": the mood, changed by the person's words
                if (told := await kept_ready(app, asks)) is not None:
                    break
        if told is not None and asks and not by_itself:
            week_chat.forget(app, f"ask:{thread}")      # an earlier rule answered: the week is no longer held here
        if told is None and asks and not by_itself and (week_said := await week_chat.answer(app, asks, f"ask:{thread}")) is not None:
            told, week_blocks = week_said.lines, week_said.blocks
        if told is not None:
            told = [line for line in (told if isinstance(told, list) else [line async for line in told]) if passes(app, line)]
            asks = ""
        models, talk, way = models or Models(app), helper.Talk(), helper.Way(aims.RESEARCH)
        if agent is not None:
            models.manner = models.of_agent = agent.told
        if question.routine is None and (style := await personal_style.told(app)):
            models.manner = f"\n\n{style}{models.manner}"         # the manner of the agent comes last, and so it counts more
        if question.routine is None and agent is None and (mood := await moods.told(app)):
            _style, note, _held = moods.turn(app, mood, question.text)
            models.manner = f"{models.manner}\n\n{_style or mood}{' ' + note if note else ''}"       # how Vox speaks at this hour, and what this question changes about it
        picture = await assembled.assemble(app, assembled.TEXT, recent_min=assembled.RECENT_MIN, but=thread) if question.routine is None and assembled.on(app) else None
        if picture is not None and (known_now := profile.held(app)) is not None:
            uses.seen(rid, known_now.ids(), forgetting.USED_IN)
        if picture is not None:
            models.settled = f"\n\n{picture.stable()}{models.manner}\n\n{dashes.TOLD}"         # for a reply in conversation: what is the same at every turn, and apart from it what is of now
            models.passing = picture.written().removeprefix(picture.stable()).strip()
            models.manner = f"\n\n{picture.written()}{models.manner}"         # who they are, the time, and what was said aloud a moment ago: as a spoken turn has it
        ask_where, free_time = False, ""        # a place near them is asked for: where they live is not known; when they are free in the time they said
        if asks and question.routine is None:
            talk = helper.talk_of([r for r in await store.context(thread) if r["id"] != rid])
            if question.act is None and (clear := rules.meant(asks, talk.last, look.now)) != asks:
                asks, look = clear, replace(look, question=clear)          # "the day after", with the day it speaks of
            asked_skill = None if question.act is not None else await helper.skill_of(app, asks, talk, agent)
            way = helper.decide(app, asks, question.act, talk, skill=asked_skill, names_own=bool(named_own(asks)), narrowed=question.sources, inside=project is not None or bool(question.files), looks=agent is not None and bool(agent.places))
            if not question.web and way.act is None and way.intent == aims.RESEARCH:
                way = helper.Way(aims.LOOKUP)
            if agent is not None and agent.places and not question.sources and not question.files and project is None:
                way, held = helper.held_to(agent, way)
                if held:
                    question = replace(question, sources=agent.places)
                    look = replace(look, only=frozenset(agent.places))
            way = helper.for_the_web(way, talk, asks, also=any(rule(app, asks) for rule in helper.TO_WEB), chosen=set(question.sources) == helper.ONLY_WEB)
        if asks and way.places is not None:
            way.request, free_time, noted = await nearby.prepare(app, way.places, look, thread, way.town)
            for line in noted:
                say({"type": "step", "name": "remember", "text": line})
            if way.request is None:
                way, ask_where = helper.Way(aims.LOOKUP), True
        if asks and question.routine is None and way.intent in (aims.LOOKUP, aims.RESEARCH):       # written from sources: how it is said, and nothing about the person
            style = await personal_style.told(app, sources=True)
            who = f"\n\n{picture.stable()}\nIt is no source: cite nothing for it, and speak of it only when their question is about themselves." if picture is not None and helper.of_theirs(asks) and not nodes.THEIRS.search(asks) else ""
            mine = f"\n\n{picture.card().brief()}" if picture is not None and picture.avatar and not who and agent is None else ""        # who Vox is, in one sentence: the same card as in a conversation
            models.manner = who + mine + (f"\n\n{style}" if style else "") + getattr(models, "of_agent", "")
        models.manner = f"{getattr(models, 'manner', '')}\n\n{dashes.TOLD}"
        if asks and question.routine is None and way.intent in (aims.LOOKUP, aims.RESEARCH) and not await personal_style.at_length(app):
            models.manner += SHORT
        to_web, web_only, no_web = way.intent == aims.RESEARCH, None, False
        if asks and to_web:
            web_only = await survey(app, helper.ONLY_WEB)
            if web.TOOL not in web_only.usable():
                way.ack, no_web = "", True                # nobody says "I'm looking this up" and then does not
        if asks and not no_web and not ask_where and (line := await warm.opener(app, rid, thread, way.intent, asks)):
            way.ack = line                                # the opener of VOX-PSN-006 replaces the acknowledgement; it is never a second one
        if asks:
            await store.way(rid, way.intent, way.ack)
            if way.ack:
                emit({"type": "ack", "text": way.ack, "intent": way.intent})
            emit({"type": "doing", "text": _DOING.get(way.intent, "Looking at what is connected"), "intent": way.intent})
        known = (Survey(()) if not asks else web_only if web_only is not None else only_a_list(replace(question, text=asks))
                 or await survey(app, question.sources, in_project=project is not None, with_files=bool(question.files)))
        if to_web:
            look = helper.looks_for(way, look, talk, asks)
            if question.routine is not None:
                look = replace(look, said=question.routine.about)
        desk = Desk(models, look, known, say)

        suggest = bool(asks) and general.suggests(asks)
        may_know = bool(asks) and way.intent == aims.LOOKUP and not chosen and project is None and question.routine is None and question.act is None and helper.product_mode(app) == "personal" and (suggest or general.fits(asks) or seeks.writes(asks))

        # What nothing here answers goes on to the web, for a person's own question in a chat that is held to no place by their choice.
        may_go_on = question.web and bool(asks) and not suggest and not chosen and project is None and question.routine is None and question.act is None
        goes_on, onward = [], False

        async def by_heart() -> dict | None:
            """What an answer from general knowledge replaces "not found" with, or None."""
            emit({"type": "doing", "text": "Answering from general knowledge"})
            if (text := await general.write(models, asks, talk.lines[-3_000:])) is None or not passes(app, text):
                return None
            say({"type": "step", "name": "write", "text": "Answered from general knowledge" if suggest else "Nothing you keep answers this, so I answered from general knowledge"})
            desk.notices.clear()
            desk.notices[general.LINE.code] = general.LINE
            return {"answer": text, "evidence": [], "gaps": [], "checks": {"answered": True, "claims": 0, "supported": 0, "unsupported": [], "unsure": [], "complete": True, "unchecked": 0, "gapsChecked": True, "byCode": False}}

        async def save(state: State, **more) -> None:
            if onward and not goes_on and not state["checks"]["answered"]:
                goes_on.append(True)
                return
            if may_know and not state["checks"]["answered"] and (known_by_heart := await by_heart()) is not None:
                state, more = {**state, **known_by_heart}, {**more, "blocks": [], "followUps": []}
            if picture is not None and picture.name and project is None and not state["checks"].get("byCode") and about_me.denies(state["answer"]):
                log.warning("about_me: an answer was about to say that it does not know them run=%s intent=%s", rid, way.intent)
                emit({"type": "reset"})
                state = {**state, "answer": await about_me.answer(app, asks, about_me.kind_of(asks) or about_me.KNOWN, passes=lambda line: passes(app, line), key=thread), "evidence": [], "gaps": [],
                         "checks": {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": True}}
                more = {**more, "blocks": [], "followUps": []}
            await epoch.settled()
            if epoch.now() != at_epoch and not state["checks"].get("byCode"):
                state, more = {**state, "answer": FORGOTTEN_MEANWHILE, "evidence": [], "gaps": [], "checks": {"answered": False, "claims": 0, "unsupported": [], "byCode": True}}, {**more, "blocks": [], "followUps": []}
            ms, answer = int((time.monotonic() - start) * 1000), state["answer"]
            if way.intent == aims.TALK and first_ms:
                state = {**state, "checks": state["checks"] | {"firstMs": first_ms[0]}}
            if free_time and to_web:            # beside the places: when they are free in the time they said, from their calendar, by code. Spoken, it comes first
                answer = f"{answer}\n\n{free_time}" if question.modality == TYPED else f"{nearby.free_said(free_time)}\n\n{answer}"
            if picture is not None and not state["checks"].get("byCode"):       # what code read out of a list is left as it stands there
                answer = assembled.name_once(answer, picture.name, said=bool(picture.name) and picture.name in (way.ack or ""))
            answer = dashes.plain(answer)
            cited = {r for c in split_claims(answer) for r in c["refs"]}
            sources = [x | {"cited": x["n"] in cited} for x in sources_of(state["evidence"])]
            shown = _shown(app, question, state, desk, to_web, look.now)
            result.update({"workId": None, "pages": []} | shown | more, id=rid, threadId=thread, question=question.text, answer=answer, sources=sources, steps=list(steps),
                          projectId=project.id if project else None, agentId=agent.id if agent else None, checks=state["checks"], gaps=state.get("gaps", []) if state["checks"]["answered"] and not to_web else [], notices=[n.as_dict() for n in desk.notices.values()], ms=ms,
                          intent=way.intent, ack=way.ack or None, card=None, routineId=question.routine.id if question.routine else None)
            if picture is not None and result["blocks"] and result["blocks"][0].get("type") == "summary" and rules.day(question.text):
                result["blocks"][0] = result["blocks"][0] | {"text": about_me.addressed(app, result["blocks"][0]["text"])}
            result["blocks"] = dashes.in_blocks(result["blocks"])
            row = result | {"blocks": shape.kept(result["blocks"], state["checks"])}
            row["answer"] = google_kept.unsaid(row["answer"])        # a forecast of Google Maps is shown and not kept
            if on_map is not None:              # what Google says is shown and not kept: only the ids of the places are
                row |= {"answer": answer.replace(on_map.text, on_map.kept), "blocks": [on_map.kept_block.model_dump(mode="json") if b["type"] == "map_places" else b for b in result["blocks"]]}
            await store.save(rid, row, desk.models.writer)
            if question.modality == TYPED:
                assembled.wrote(app)        # a spoken conversation that is open knows it from its next turn on
            remembered = [x for x in sources if x["kind"] in ("memory", "project_memory")]
            used = tuple(x["ref"]["itemId"] for x in remembered if x["cited"])
            uses.seen(rid, [x["ref"]["itemId"] for x in remembered], forgetting.USED_IN)
            uses.seen(rid, used, forgetting.MENTIONS)
            uses.seen(rid, [done.item for done in kept if done.item], forgetting.SOURCE)
            await uses.link(app.state.store.pool, rid)
            await uses.note(app.state.store.pool, uses.Use(uses.CITED if used else uses.KEPT, thread, run_id=rid, found=len(remembered), item_ids=used,
                                                           kept_ids=tuple(done.item for done in kept if done.item)))
            log.info("ask: finished run=%s ms=%d steps=%d places=%d outcome=%s", rid, ms, len(steps), len(sources),
                     "answered" if state["checks"]["answered"] else "declined")
            if result["blocks"]:
                emit({"type": "blocks", "blocks": result["blocks"]})
            if result["followUps"]:
                emit({"type": "follow_ups", "followUps": result["followUps"]})
            emit({"type": "done", **result})

        if told and picture is not None:
            companion.passed(" ".join(told))
        if not asks:                    # there is nothing to look up: what happened is the answer
            await save({"answer": " ".join(dict.fromkeys([*(done.line for done in kept), *(told or ())])), "evidence": [],
                        "checks": {"answered": told is not None, "claims": 0, "unsupported": [], "byCode": told is not None}}, **({"blocks": answer_blocks.dumped([on_map.block]), "followUps": []} if on_map is not None else {"blocks": week_blocks, "followUps": []} if week_blocks else {}))
            return result
        if ask_where:                   # asked once: the answer to it is kept, and the question is then answered (helper.decide)
            await save({"answer": nearby.WHICH_PLACE, "evidence": [], "checks": {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": True}})
            return result

        if to_web and way.places is not None and (found := await places.on_google(app, way.places, way.town or await assembled.place_of(app) or maps.HOME, spoken=question.modality != TYPED)) is not None and passes(app, found.text):
            on_map = found
            beside = [answer_blocks.Summary(text=free_time[:600])] if free_time else []
            await save({"answer": found.text, "evidence": [], "checks": {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": True}},
                       blocks=answer_blocks.dumped([found.block, *beside]), followUps=[])
            return result
        if to_web and way.places is not None and (listed := await places.near(app, way.places, way.town or await assembled.place_of(app))) is not None and passes(app, listed):
            await save({"answer": listed, "evidence": [], "checks": {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": True}})
            return result               # from the map, by code. Nothing found there: the web is asked, as before

        async def ask_back(card: dict | None) -> None:
            if card is not None:
                await store.put_card(rid, card)
                result["card"] = cards.shown(card)
                emit({"type": "card", "card": result["card"]})

        try:
            made = await helper.answer(app, way, look, known, models, talk, asks, run=rid, say=say, fine=lambda line: passes(app, line))
        except asyncio.CancelledError:
            if way.intent == aims.TALK and words and epoch.now() == at_epoch:        # they wrote again before it was finished: what they saw of it was said
                await asyncio.shield(store.cut_short(rid, "".join(words).strip()))
            raise
        if made is not None:
            text = made.answer if made.by_code or passes(app, made.answer) else REFUSED
            with_it = {"workId": made.work} | ({"blocks": answer_blocks.dumped([made.block])} if made.block is not None else {})
            if made.work:
                await store.works(rid, made.work)
            await save({"answer": text, "evidence": [], "checks": {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": made.by_code}}, **with_it)
            await ask_back(made.card if text is made.answer else None)
            return result
        if may_know and suggest and (heart := await by_heart()) is not None:
            await save(heart, blocks=[], followUps=[])
            return result
        onward = may_go_on and way.intent == aims.LOOKUP and helper.goes_on_to_the_web(app, way, asks, known, await survey(app, helper.ONLY_WEB))
        desk.goes_on = onward
        only_web = onward and helper.no_place_of_its_own(agent) and general.fits(asks)
        first = {"question": look.question if to_web else asks, "history": [] if to_web else await store.history(thread, before=rid), "started": start}
        if only_web:                    # a general question goes there at once (the owner, 2026-12-29): the look through what they keep was the longest wait
            goes_on.append(True)
        else:
            try:
                await graph_library.walk(build(desk, save), first, max_steps=MAX_STEPS)
            finally:
                nodes.end_early(desk)
        if goes_on:
            way, to_web = helper.Way(aims.RESEARCH, way.ack or helper.ACK_WEB, request=outward.words_for(asks)), True         # a greeting that was said stays: no second one
            await store.way(rid, way.intent, way.ack)
            emit({"type": "reset"})
            emit({"type": "ack", "text": way.ack, "intent": way.intent})
            emit({"type": "doing", "text": _DOING.get(way.intent, "Looking on the web")})
            look, known = replace(helper.looks_for(way, look, helper.Talk(begun=talk.begun and talk.last_intent == aims.TALK), asks), seen=()), await survey(app, helper.ONLY_WEB)       # an empty talk: what was said before does not go along
            desk = Desk(models, look, known, say)
            try:
                await graph_library.walk(build(desk, save), {"question": look.question, "history": [], "started": time.monotonic()}, max_steps=MAX_STEPS)
            finally:
                nodes.end_early(desk)
        if to_web and result["checks"]["answered"] and web.needs_care(look.question) and question.routine is None:
            emit({"type": "notice", "notice": (care := Notice("general", web.GENERAL)).as_dict()})
            await store.add_notice(rid, care.as_dict())
        if question.routine is None and (question.web or to_web):
            await ask_back(await helper.next_card(app, way, talk, known, models, look, question=asks, answered=result["checks"]["answered"], looked=not result["notices"] or bool(result["sources"])))
        if waiting:
            await store.add_steps(rid, waiting)
            if (questions := next((x["questions"] for x in waiting if x.get("questions")), None)) and _with_blocks(app):
                result["followUps"] = [f.model_dump() for f in shape.asked_next(questions)]
                emit({"type": "follow_ups", "followUps": result["followUps"]})
                await store.asks_next(rid, result["followUps"])
    return result
