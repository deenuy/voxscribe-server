"""Which way a request goes, and the ways that look at nothing the person keeps (VOX-GOL). graph.py asks here first.

    request -> aims.of (rules) -> goal      offer.py: what Vox can do for it, and a card "where to start"
                               -> draft     draft.py: a text to check
                               -> work      app/local/ask/work/: long work beside the conversation, which ends in a page
                               -> routine   routines/propose.py: the read-back, and a card with the yes
                               -> research  the graph of Ask, for the web alone (web_steps.py)
                               -> lookup    the graph of Ask as it was
    a pressed option           -> what its row says that it does (cards.py)

One model call for a goal, one for a draft, one for a routine. After an answer there may be one card: go on with the goal, or look on
the web for what was not found in what they keep. The words for that search are what the person asked, and it is done after their yes.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from pydantic import BaseModel

from app.local import about_me, assembled, companion
from app.local.ask import (
    aims,
    cards,
    draft,
    nearby,
    offer,
    outward,
    person,
    rules,
    seeks,
    web,
)
from app.local.ask import talk as talking
from app.local.ask.answer import actions
from app.local.ask.models import Models
from app.local.ask.personal.store import Agent
from app.local.ask.routines import propose, service
from app.local.ask.routines import store as routines
from app.local.ask.routines.words import DAY_NAMES, When, clock
from app.local.ask.skills import find as skills
from app.local.ask.skills.store import Skills
from app.local.ask.survey import Survey, named_own
from app.local.ask.tools.base import Look
from app.local.ask.work import kinds, lane
from app.local.companion.profile import TALKED
from app.local.egress import rules as by_rule
from app.local.memory_store import forgetting, uses
from app.local.notes import lately as notes
from app.local.tools import web_search
from app.local.tools.network import product_mode

log = logging.getLogger("app.local.ask.helper")

ONLY_WEB = frozenset({web.SOURCE})
# What is kept ready and told by rule, with no model and no search: (app, the question) -> the lines, or None when it is not theirs.
# A feed adds itself when the engine starts (app/local/feeds/service.py).
BY_RULE: list = []
# (app, text) -> whether the web answers these words and nothing the person keeps does. Whoever knows such questions adds a rule.
TO_WEB: list = []
ACK_WEB = "On it. I'm looking this up on the web."
ACK_ROUTINE = "Let me set out what I would do."
RECALL_S = 0.6
TOPIC_HOLDS = 3         # so many messages after the last that named it, a topic is still what they talk about
POINTS_BACK = 7         # "who directed it?": so short and with a word that points back, its words alone would find nothing on the web. The reply says that it would have to look
BRIEF = 6               # a remark of so few words to an agent that looks things up is a remark
_LOOK_IT_UP = re.compile(r"^(?:(?:yes|yeah|yep|sure|ok|okay|please|go on|go ahead|then)[\s,.!]+)*(?:please )?(?:look|check|search|find)(?: (?:it|that|this))?(?: up| out)?(?: (?:please|then|for me))?[\s.!]*$", re.I)


@dataclass
class Way:
    """What was decided for this request."""

    intent: str
    ack: str = ""
    act: dict | None = None             # of the option that was pressed
    request: str = ""                   # what the person wants, when the option stands for other words than its own
    skill: skills.Found | None = None   # what they want done as a skill says
    places: nearby.Places | None = None     # a place near them is asked for (ask/nearby.py): the web is asked, with their town
    town: str = ""                      # the town they just said, when it was asked for
    told: str = ""                      # a line by rule, and nothing else: a search that they asked for does not go out, and why
    about: str = ""                     # a question of theirs about themselves: which kind (about_me.py). Nothing is looked up for it


@dataclass
class Talk:
    """What this conversation has so far."""

    said: str = ""                      # what they told about themselves and their goal
    lines: str = ""                     # the last answers, shortened
    before: list[str] = field(default_factory=list)     # requests that went to the web
    goal_card: dict | None = None
    last_intent: str = ""
    begun: bool = False                 # somebody has said something in it before
    open_skill: str = ""                # the skill they named, while it is asked what to work on
    last: str = ""                      # what they asked before
    open_action: str = ""               # what they asked to have done, while a question about it is open
    open_place: str = ""                # the place near them that they asked for, while it is asked where they live
    turns: list[tuple[str, str]] = field(default_factory=list)      # all of it, for a reply in conversation (talk.py): what they said, and what Vox answered
    topic: bool = False                 # they are talking about something: a film, faith, politics (companion.is_topic)


def talk_of(runs: list[dict]) -> Talk:
    """From the rows of the conversation. Only what the person typed counts as said: never an answer, a page or a routine's work."""
    t = Talk(said=web.said_in(runs), begun=bool(runs))
    for r in runs:
        mine = r.get("routineId") is None
        if mine:
            t.turns.append((r["question"], r["answer"] or ""))
        if mine and r["intent"] == aims.RESEARCH:
            t.before.append(r["question"])
        if r["intent"] == aims.GOAL and r.get("card"):
            t.goal_card = r["card"]
        t.last_intent = r["intent"] or aims.LOOKUP
        t.open_skill = r["question"] if r["intent"] == aims.WORK and not r.get("workId") and (r["answer"] or "").rstrip().endswith("?") else ""
        t.last = r["question"] if mine else t.last
        t.open_action = r["question"] if r["intent"] == aims.ACTION and not r.get("blocks") and (r["answer"] or "").rstrip().endswith("?") else ""
        t.open_place = r["question"] if (r["answer"] or "") == nearby.WHICH_PLACE else ""
    t.topic = any(companion.is_topic(they) for they, _ in t.turns[-TOPIC_HOLDS:])
    t.lines = "\n".join(f"They: {r['question'][:300]}\nYou: {(r['answer'] or '')[:400]}" for r in runs[-2:])
    return t


async def skill_of(app, text: str, talk: Talk, agent: Agent | None = None) -> skills.Found | None:
    """The skill that they ask for. In the chat of an agent its own skills answer to their words, and one that leads begins with the first of them; any other is still there by its title. "A shop for used bicycles" after "What is the idea?" goes with the skill that asked."""
    if product_mode(app) != "personal":
        return None
    active = [k.skill for k in await Skills.for_app(app).all() if k.active]
    if (found := skills.find(text, active)) is None and talk.open_skill and not text.rstrip().endswith("?"):
        found = skills.find(f"{talk.open_skill} {text}", active)
    if agent is None or found is not None and found.named:
        return found
    own = [s for name in agent.skills for s in active if s.name == name]
    if (found := skills.find(text, own)) is None and agent.leads and own and not talk.begun and len(text.split()) >= 3 and not text.rstrip().endswith("?"):
        found = skills.Found(own[0], text.strip(), True)
    return found


def for_the_web(way: Way, talk: Talk, text: str, *, also: bool = False, chosen: bool = False) -> Way:
    """A way to the web with what may go out as its request, or another way when nothing may (outward.py). `also`: a rule knows that the web answers this (TO_WEB). `chosen`: they chose the web for this question."""
    if way.intent == aims.LOOKUP and outward.unclear(text) and not named_own(text):
        return Way(aims.TALK, told=outward.UNCLEAR_WRITTEN)     # nothing of it could go after the look through what they keep, and no card could ask for it
    if way.places is not None:              # the map and the web are asked with its words: only those of the question, and of a town only the town
        if (clean := nearby.asks(outward.near(talk.open_place if way.town else text))) is None or way.town and not outward.place(way.town):
            return Way(aims.TALK, told=outward.UNCLEAR_WRITTEN)
        by_rule.note(by_rule.NEAR)
        return replace(way, places=replace(way.places, what=clean.what, within=clean.within), town=outward.place(way.town) if way.town else "")
    if way.intent != aims.RESEARCH:
        return way
    pressed = chosen or way.act is not None or bool(way.request)
    if out := outward.words_for(way.request or text, pressed=pressed, goes_on=talk.last_intent == aims.RESEARCH) or (outward.plain_question(text) if also else ""):
        by_rule.note(by_rule.CHOSEN if chosen else by_rule.YES if pressed else by_rule.ASKED if outward.asked_for(text) else by_rule.NEEDS_A_SOURCE if outward.question_in(text) else by_rule.GOES_ON)
        return replace(way, request=out)
    log.info("ask: nothing of it goes to the web")
    if outward.unclear(asked := way.request or text) or pressed and not outward.worked_out(asked):      # they asked for a search, or pressed for one: never in silence, and never answered as if it was looked up
        return Way(aims.TALK, told=outward.UNCLEAR_WRITTEN)
    return Way(aims.LOOKUP if outward.worked_out(text) else aims.TALK)           # a remark, a feeling, a view: it is answered in conversation


def held_to(agent: Agent, way: Way) -> tuple[Way, bool]:
    """An agent with places of its own looks there and nowhere else. (the way, whether the look is held to them)"""
    if way.intent == aims.LOOKUP and set(agent.places) == ONLY_WEB:
        return Way(aims.RESEARCH, ACK_WEB), False
    if way.intent == aims.RESEARCH and way.act is None and web.SOURCE not in agent.places:
        return Way(aims.LOOKUP), True
    return way, way.intent == aims.LOOKUP


# Places that only have lists. In them no question of general knowledge can be answered, so none is looked for there.
_LISTS = frozenset(("apple-calendar-and-reminders", "things", "reminders", "commitments"))


def only_lists(agent: Agent | None) -> bool:
    return agent is not None and bool(agent.places) and set(agent.places) <= _LISTS


def no_place_of_its_own(agent: Agent | None) -> bool:
    """Whether a general question to this agent may go straight to the web. One that is for books or recordings looks there first."""
    return agent is None or not agent.places or web.SOURCE in agent.places or only_lists(agent)


# Who, when or where of something: when it is no view, what they keep may know it ("When is the rent due?"), and no reply from memory stands in for that.
_NAMES_ONE = re.compile(r"(?:and |but |so )?(?:who|when|where)\b(?!.*\b(?:you|your)\b)", re.I)


def decide(app, text: str, act: dict | None, talk: Talk, *, skill: skills.Found | None = None, names_own: bool, narrowed: tuple[str, ...], inside: bool, looks: bool = False) -> Way:
    """`narrowed`: the places the person chose for this question. `inside`: it has a project or files, which come first. `looks`: it is said to an
    agent whose work is to look things up, which goes on doing so.

    Talk is the rule (VOX-PSN-010). A turn is looked up only when it asks for something that a source can answer (seeks.py), and worked on only
    when it asks for a text, a page, a goal or a routine (aims.py)."""
    if act is not None:
        kind = act.get("kind", "")
        if kind == propose.YES:
            return Way(aims.ROUTINE, act=act)
        request = act.get("ask", "")
        if kind == aims.ROUTINE:
            return Way(aims.ROUTINE, ACK_ROUTINE, act, request)
        if kind == aims.RESEARCH:
            return Way(aims.RESEARCH, ACK_WEB, act, request)
        if kind == aims.DRAFT:
            return Way(aims.DRAFT, draft.ACK, act, request)
        if kind == aims.WORK:
            return Way(aims.WORK, "", act, request)
        if kind == aims.TALK:                   # a yes or a no to what Vox asked in a conversation (ask/yes.py): answered, never looked up
            return Way(aims.TALK)
        return Way(aims.LOOKUP)
    if product_mode(app) != "personal":
        return Way(aims.LOOKUP)
    if talking.in_danger(text):
        return Way(aims.TALK)
    about = about_me.kind_of(text) if not inside and about_me.on(app) else None
    # What Vox can do keeps its own way, also in the middle of a talk: a reminder, an event, a draft, a piece of work, a routine, a search.
    only_talk = actions.wanted(text) is None and aims.of(text, names_own=names_own, thread_has_goal=bool(talk.said)) == aims.LOOKUP
    if not inside and not narrowed and only_talk and about in (None, TALKED) and seeks.of_this_chat(text, talk.turns):
        return Way(aims.TALK)                   # "what did I say about ...?", "sum up our chat": the conversation itself knows it, and more of it than the last three things they said
    if about is not None:
        return Way(aims.TALK, about=about)
    if skill is not None and skill.named:
        return Way(aims.WORK, skill=skill)
    if actions.wanted(text) is not None:
        return Way(aims.ACTION, request=text)
    if talk.open_action and len(text.split()) <= 12 and not text.rstrip().endswith("?"):       # "at four", after "What time should I set it for?"
        return Way(aims.ACTION, request=f"{talk.open_action.rstrip(' .!')} {text}")
    if assembled.on(app) and not inside and (not narrowed or set(narrowed) == ONLY_WEB):       # a place near them: the web with their town, and nothing of what they keep
        if talk.open_place and (town := nearby.town_said(text)) and (asked := nearby.asks(talk.open_place)) is not None:
            return Way(aims.RESEARCH, ACK_WEB, places=asked, town=town)
        if (asked := nearby.asks(text)) is not None:
            return Way(aims.RESEARCH, ACK_WEB, places=asked)
    if inside:
        return Way(aims.LOOKUP)
    if narrowed:
        return Way(aims.RESEARCH, ACK_WEB) if set(narrowed) == ONLY_WEB else Way(aims.LOOKUP)
    if not names_own and any(rule(app, text) for rule in TO_WEB):
        return Way(aims.RESEARCH, ACK_WEB)
    if only_talk and talk.begun and talk.topic and not names_own and not of_theirs(text) and (len(text.split()) > POINTS_BACK or not rules.leans(text)) and seeks.fact(text) and seeks.source(text) in (seeks.WORLD, "") and not seeks.request(text):
        return Way(aims.RESEARCH, ACK_WEB)      # a fact on it is looked up, and at once on the web: nothing they keep was asked for, and the look through it was the longest wait
    if talking.small(text) and (not names_own or talking.feels(text) or companion.is_told(text)):
        return Way(aims.TALK)                   # something is told: it is answered, and not looked up
    if rules.lists(text) is not None:           # "what else is on my list?" has a list for its answer
        return Way(aims.LOOKUP)
    if skill is not None and not names_own and not aims.AGAIN.search(text):
        return Way(aims.WORK, skill=skill)
    if talk.last_intent == aims.TALK and talk.last and not names_own and _LOOK_IT_UP.match(" ".join(text.split())):
        return Way(aims.RESEARCH, ACK_WEB, request=talk.last)       # "yes, look it up", after a reply in conversation that offered to: what they asked before is looked up
    if only_talk and talk.begun and (talk.topic or companion.is_topic(text)) and not (_NAMES_ONE.match(text) and not outward.view(text)) and not outward.exact(text) and seeks.talked_over(text, names_own=names_own, on_topic=companion.is_topic(text)):
        return Way(aims.TALK)                   # a question on what they are talking about is part of the talk
    kind = aims.of(text, names_own=names_own, thread_has_goal=bool(talk.said))
    if kind == aims.LOOKUP and not names_own and len(text) <= talking.MOST_CHARS:
        why = seeks.source(text, after=seeks.TALKED if talk.last_intent == aims.TALK else seeks.LOOKED if talk.last_intent in (aims.LOOKUP, aims.RESEARCH) else "")
        if not why and (not looks or seeks.to_vox(text) or "?" not in text and len(text.split()) <= BRIEF):
            return Way(aims.TALK)               # nothing in it asks for a source: it is answered in conversation
        if (why in (seeks.WORLD, seeks.THEIRS, seeks.TASK, seeks.SEARCH) or why == seeks.GOES_ON and len(text.split()) > POINTS_BACK) and not looks and outward.view(text):
            return Way(aims.TALK)               # a view, or a word about themselves: no source knows it. Any other question is looked for in what they keep, and on the web only when it needs a source
        log.info("ask: looked up why=%s", why or "agent")
    if kind == aims.LOOKUP and talk.last_intent == aims.RESEARCH and not names_own and rules.leans(text):
        kind = aims.RESEARCH                    # "what about the other one?" goes on where the last answer came from
    return Way(kind, {aims.RESEARCH: ACK_WEB, aims.DRAFT: draft.ACK, aims.ROUTINE: ACK_ROUTINE, aims.GOAL: offer.ACK}.get(kind, ""))


@dataclass
class Told:
    """An answer that needed no graph."""

    answer: str
    card: dict | None = None
    by_code: bool = False
    work: str | None = None             # the long work that was begun
    block: BaseModel | None = None      # what the answer is, when it is more than its words


async def _remembered(look: Look, survey: Survey, text: str, say: Callable[[dict], None], run: str) -> str:
    """What the person told VoxScribe about themselves that bears on this. Nobody waits long for it. `run`: the answer it is for."""
    about = person.begin(look, survey, text)
    if about is None:
        return ""
    await asyncio.sleep(0)
    for _ in range(int(RECALL_S / 0.05)):
        if about.done:
            break
        await asyncio.sleep(0.05)
    found = about.take()
    if found:
        say({"type": "step", "name": "act", **person.step(found)})
        uses.seen(run, [e["ref"]["itemId"] for e in found if "itemId" in (e.get("ref") or {})], forgetting.USED_IN)
    return "\n".join(e["text"] for e in found)


async def answer(app, way: Way, look: Look, survey: Survey, models: Models, talk: Talk, text: str, *, run: str, say: Callable[[dict], None], fine: Callable[[str], bool]) -> Told | None:
    """The answer of a way that is no graph, or None: the graph goes on with it."""
    if way.told:
        _token(say)(way.told)
        return Told(way.told, by_code=True)
    if way.intent == aims.GOAL:
        about = await _remembered(look, survey, text, say, run)
        say({"type": "step", "name": "write", "text": "Working out what I can do for this"})
        made = await offer.make(models, survey, text, f"{talk.said}\n\n{talk.lines}".strip(), about,
                                await routines.Store.for_app(app).in_thread(look.thread), _token(say), fine)
        return Told(made.text, _with_requests(made.card, talk.said or text), made.by_code)
    if way.intent == aims.DRAFT:
        about = await _remembered(look, survey, f"{text} about me", say, run)
        say({"type": "step", "name": "write", "text": "Writing a first version"})
        body = await draft.write(models, way.request or text, talk.lines, f"{talk.said}\n{about}".strip(), _token(say))
        if body == draft.NOTHING:
            return Told(body, by_code=True)
        _token(say)(f"\n\n{draft.END}")
        return Told(f"{body}\n\n{draft.END}")
    if way.about:
        said = await about_me.answer(app, text, way.about, passes=fine, key=look.thread)
        _token(say)(said)
        companion.passed(said)
        return Told(said)
    if way.intent == aims.TALK:
        body, by_code = await talking.write(models, text, talk.lines, "\n\n".join(filter(None, (await _remembered(look, survey, f"{text} about me", say, run), await notes.lately(app, but=look.thread)))), _token(say), fine, about_me.plan(app, text) if companion.on(app) and await about_me.settings(app) else None, turns=talk.turns, key=look.thread)
        return Told(body, by_code=by_code)
    if way.intent == aims.ACTION:
        said, card = await actions.prepare(app, way.request, run=run, thread=look.thread, now=look.now)
        return Told(said, by_code=True, block=card)
    if way.intent == aims.WORK:
        return await _work(app, way, look, survey, talk, text, run, getattr(models, "of_agent", ""))
    if way.intent != aims.ROUTINE:
        return None
    if way.act is not None and way.act["kind"] == propose.YES:
        return await _begin(app, way.act["routine"], look.thread, say)
    if (source := survey.of_web()) is not None and not source.usable:
        say({"type": "notice", "notice": source.notice().as_dict()})
        return Told("I can't do that now: it needs a web search.", by_code=True)
    say({"type": "step", "name": "plan", "text": "Working out what to look for, and when"})
    plan = await propose.prepare(models, way.request or text, talk.said, look.names)
    return Told("I can do that by myself, and bring you only what you have not seen. This is what I would do:", propose.card(plan), by_code=True)


async def _work(app, way: Way, look: Look, survey: Survey, talk: Talk, text: str, run: str, manner: str = "") -> Told:
    """It is begun and goes on by itself. What the person said about themselves goes with it, and stays on this machine."""
    if way.skill is not None:
        return await _as_skill(app, way.skill, look, survey, talk, run, manner)
    request = way.request or text
    kind = (way.act or {}).get("recipe") or kinds.of(request) or kinds.REPORT
    if kind in kinds.NEEDS_WEB and (source := survey.of_web()) is not None and not source.usable:
        return Told("I can't do that now: it needs the web, and that is turned off or does not answer. You can see it under Tools.", by_code=True)
    made = await lane.begin(app, way.act, request, f"{talk.said}\n{text if way.act is None else ''}".strip()[-3_000:], look.thread, run)
    if made is None and product_mode(app) == "personal":
        return Told("Nothing in this conversation waits for a change. Open the conversation that the page came from, and tell me there.", by_code=True)
    if made is None:
        return Told("That kind of work is not part of this product.", by_code=True)
    said, work = made
    return Told(said, by_code=True, work=work or None)


async def _as_skill(app, found: skills.Found, look: Look, survey: Survey, talk: Talk, run: str, manner: str = "") -> Told:
    """A skill that is named with nothing to work on asks for it in its own words, and the next message is taken for the answer."""
    skill = found.skill
    if len(found.on) < 3:
        return Told(skill.asks if skill.asks.endswith("?") else f"{skill.asks.rstrip('.')}?", by_code=True)
    web_off = (source := survey.of_web()) is not None and not source.usable
    if web_off and skill.research != "none" and not skill.guide:
        return Told(f"The skill {skill.title} needs the web, and that is turned off or does not answer. You can see it under Tools.", by_code=True)
    if skill.research == "none" and not look.files and any(p.files for p in skill.parts):
        return Told(skill.asks if skill.asks.endswith("?") else f"{skill.asks.rstrip('.')}?", by_code=True)
    kept = await Skills.for_app(app).get(skill.name)
    if kept is None:
        return Told("That skill is not there any more. You can see yours under Skills.", by_code=True)
    said, work = await lane.begin_skill(app, kept.skill, kept.text, found.on, talk.said[-3_000:], look.thread, run, look.files, (await Skills.for_app(app).version(skill.name) or {}).get("files", []) if kept.own else [], web=not web_off, manner=manner)
    if any(p.files for p in kept.skill.parts) and not look.files:
        said += "\n\nNo file came with this, so I cannot say what your code already has. To have it read, stop this, add up to ten files with the +, and ask again."
    return Told(said, by_code=True, work=work)


def _token(say: Callable[[dict], None]) -> Callable[[str], None]:
    return lambda words: say({"type": "token", "text": words})


def _with_requests(card: dict | None, goal: str) -> dict | None:
    """An option of a routine is said without a time ("alert me to new roles"), and one is asked for."""
    for o in (card or {}).get("options", ()):
        if o["act"]["kind"] == aims.ROUTINE and not aims.AGAIN.search(o["text"]):
            o["act"]["ask"] = f"{o['text']} every weekday"
    return card


async def _begin(app, plan: dict, thread: str, say: Callable[[dict], None]) -> Told:
    """After the yes. What is said comes from the row."""
    r, how = await service.begin(app, plan, thread)
    if r is None:
        return Told(f"You have {routines.MOST} routines already, and that is as many as I keep at a time. Pause or delete one under Routines, and ask me again.", by_code=True)
    if how == "already":
        return Told(f"I already do that: \"{r.title}\", {When(r.days, r.at_minute)}. You can change it under Routines.", by_code=True)
    say({"type": "step", "name": "routine", "text": "Created routine", "routineId": r.id})
    first = first_time(r, service.now_of(app))
    text = (f"Done. The first one comes here {first}, then {When(r.days, r.at_minute)}. Each has at most eight new finds with their pages. "
            "I leave out what I have shown you before, and when nothing new turns up I say so in one line.")
    return Told(text, cards.make("Would you like to see the first one now?", [("Show me the first one now", {"kind": propose.NOW, "id": r.id}), ("I'll wait", {"kind": propose.NO})]), by_code=True)


def first_time(r: routines.Routine, now) -> str:
    from app.local.context import zone

    at, today = r.next_at.astimezone(zone(r.zone)), now.astimezone(zone(r.zone)).date()
    days = (at.date() - today).days
    return f"{'today' if days == 0 else 'tomorrow' if days == 1 else f'on {DAY_NAMES[at.weekday()]}'} at {clock(r.at_minute)}"


async def next_card(app, way: Way, talk: Talk, survey: Survey, models: Models, look: Look, *, question: str, answered: bool, looked: bool) -> dict | None:
    """One card after an answer, when there is something to go on with."""
    if way.intent == aims.LOOKUP:
        source = survey.of_web()
        if answered or not looked or source is None or not source.usable or rules.lists(question) or product_mode(app) != "personal" or look.inside or not outward.words_for(question, pressed=True):
            return None
        return cards.make("That is not in what you keep here. Shall I look on the web?", [("Yes, look on the web", {"kind": aims.RESEARCH, "ask": question}), ("Not now", {"kind": propose.NO})],
                          detail=f"Your question goes to {web_search.SENT_TO} as search words. Nothing of what you keep goes with it")
    if way.intent != aims.RESEARCH or not answered or talk.goal_card is None:
        return None
    wanted = next((o for o in talk.goal_card["options"] if o["act"]["kind"] == aims.ROUTINE), None)
    if wanted is None or talk.goal_card["chosen"] == wanted["key"] or await routines.Store.for_app(app).in_thread(look.thread):
        return None
    plan = await propose.prepare(models, wanted["act"].get("ask") or wanted["text"], talk.said, look.names)
    when = When(tuple(plan["days"]), plan["at_minute"])
    return propose.card(plan, f"Want me to bring you what is new {when}? {plan['title']}")


# A question with one of these speaks of something of theirs, and its words would tell it.
_OF_THEIRS = re.compile(r"\b(?:my|mine|myself|our|ours|me|us|i (?:said|wrote|promised|owe|agreed|told|met|recorded|saved|noted))\b", re.I)


def of_theirs(text: str) -> bool:
    return bool(named_own(text)) or _OF_THEIRS.search(text.replace("\u2019", "'")) is not None


def goes_on_to_the_web(app, way: Way, text: str, survey: Survey, web_: Survey) -> bool:
    """Whether a question that nothing they keep answers is looked up on the web at once, without a question back (VOX-GOL-010; the owner, 2026-12-29).
    Only a question that needs a source, without what they say about themselves beside it (outward.py), and not when they ask for something to be done, got or made: a question goes to the web by itself, a request
    never does (the owner, 2026-12-31). After a request that nothing kept answers, the card asks whether to look on the web (next_card).
    Only the words of that question go, and nothing that was read or said here."""
    return way.intent == aims.LOOKUP and product_mode(app) == "personal" and bool(out := outward.asked_for(text) or outward.question_in(text)) and not of_theirs(out) and not seeks.request(text) and rules.lists(text) is None and web.TOOL in web_.usable()


def looks_for(way: Way, look: Look, talk: Talk, text: str) -> Look:
    """How the graph looks, for the web. Only what may go out goes along (outward.py): `way.request` was made of it, or by a place near them."""
    return replace(look, question=way.request or text, web=True, said=talk.said, before=[q for x in talk.before if (q := outward.words_for(x))], only=ONLY_WEB,
                   soon=talk.begun and way.act is None and way.places is None and not look.only and outward.alone(text))
