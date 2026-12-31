"""Where a question meets Career Scout: the one place in which Vox passes something on, and the door to a chat with the agent itself.

    typed(...)      in Ask (ask/graph.py). In the agent's own chat: chat.py. In a chat with Vox: a question about roles, and nothing else
    aloud(...)      said to Vox, after every other rule about routines (ask/routines/dialog.py)

Vox holds no logic of looking for work: it knows that such a question is the agent's (`wants`), says what the agent found last, or hands the
work over and says so. It never waits for it. Rules only, no model. What is not clearly about roles is not taken.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

from app.local import answer_blocks
from app.local.ask import cards, offline
from app.local.ask import talk as talking
from app.local.ask.personal.store import Agent, Agents
from app.local.ask.routines import dialog, facts, research, roundup, service, spoken
from app.local.ask.routines.store import NETWORK_OFF, NEW, NOTHING_NEW, Routine, Store
from app.local.ask.scout import ID, handover
from app.local.ask.store import TYPED, AskStore
from app.local.context import zone
from app.local.errors import ConflictError
from app.local.harness.tasks import DONE, Tasks

log = logging.getLogger("app.local.ask.scout.desk")

FIND, RESULTS = "find", "results"
PROFILE = "scout.profile"       # what the option of a card does: a change of the profile, after the person's yes
LAST_FOR = 30                   # conversations of which it is known which find was spoken of last
READ_AGAIN = 60                 # pieces of its work in which a newer reading of a posting is looked for

_ROLES = re.compile(r"\b(?:job|founding|leadership|startup|engineering|engineer|cto|vp|head of \w+|new|open)\s+(?:\w+\s+){0,2}?(?:roles?|jobs?|positions?|openings?|postings?)\b|\bjob (?:search|hunt|roundup)\b|\b(?:what|which|any) (?:roles|jobs)\b|\bfounding (?:engineer|role)", re.I)
_SCOUT = re.compile(r"\b(?:career|job|my) scout\b|\bthe scout\b", re.I)
_FIND = re.compile(r"\b(?:find|look for|looking for|search for|hunt for|check for|get me|look again|search again|look now|go look)\b", re.I)
_TOLD = re.compile(r"^(?:well |so |hey |vox |and )*i(?:'ve|'m|'d)?\b(?! (?:want|need|would) to (?:see|know|hear))", re.I)      # "I have a new job" is told, and asks for nothing
_HAVE = re.compile(r"\b(?:how|any|what|which|show|tell me|did|has|have|found|find anything|latest|new|results?|come up|came in|got)\b", re.I)
# Words of something else that has roles or jobs in it: another tool's work, a routine that is being set up, a text to write, a person.
_NOT = re.compile(r"\b(?:remind|reminder|calendar|meeting|interview|e-?mails?|inbox|every (?:day|week\w*|morning|evening)|each (?:day|week\w*|morning)|daily|weekly|alert me|routines?|draft|write|letter|resume|cv|"
                  r"print|cron|background jobs?|my (?:old|last|previous|current|new) jobs?|role ?play|role of|roles of)\b", re.I)
_PLAIN = frozenset("any new open founding founder engineer engineering leadership startup startups role roles job jobs position positions opening openings posting postings find look search hunt check get again now"
                   " please me my for career scout ask tell show the more other latest today morning head lead cto vp have has did".split())


@dataclass
class Told:
    """An answer of the agent, or of Vox about its work."""

    answer: str
    items: list[dict] = field(default_factory=list)
    summary: str = ""
    card: dict | None = None
    about: str = ""             # the find it was about, so that "save it" means that one


def wants(text: str) -> tuple[str, str] | None:
    """(find or results, what is looked for this once) of words to Vox. None: they are not about roles for the person."""
    said = " ".join(text.replace("’", "'").split())
    named = _SCOUT.search(said) is not None
    if len(said) > 240 or _NOT.search(said) or talking.in_danger(said) or not (named or _ROLES.search(said)):
        return None
    if _FIND.search(said) and not re.search(r"\b(?:did|has|have|what)\b.*\bfind|\bfound\b", said, re.I):
        own = [w for w in offline.terms(research.impersonal(said) or said) if w not in _PLAIN]
        return FIND, said if own and not re.search(r"\bagain\b", said, re.I) else ""
    return (RESULTS, "") if _HAVE.search(said) and _TOLD.match(said) is None else None


async def looked_after(app) -> Routine | None:
    """The routine that the agent looks after, the active one first."""
    return next((r for r in await Store.for_app(app).all() if r.owner is not None), None)


async def latest(app, r: Routine) -> tuple[dict, list[dict]] | None:
    """(its last time that found something, the finds), as they are known now."""
    store = Store.for_app(app)
    run = next((x for x in await store.history(r.id) if x["outcome"] == NEW), None)
    return await as_known(app, run, await store.kept(run["id"])) if run else None


async def as_known(app, run: dict, items: list[dict]) -> tuple[dict, list[dict]]:
    """The same time and finds, told with the newest reading of each posting: a fact that was missed or misread then is not said again when the
    agent has read that posting since. The rows stay as they were written, and a time in the shadow gives its reading and no find."""
    newer: dict[str, dict] = {}
    for task in await Tasks.for_app(app).lately(ID, READ_AGAIN):        # the newest first
        if task.state == DONE and task.result and task.ended_at > run["ended_at"]:
            for x in task.result["items"]:
                newer.setdefault(x["key"], x["fields"])
    summary, known = run["summary"] or "", []
    for x in items:
        fields, line = newer.get(x["key"]), x["fields"].get("line")
        if line and fields and fields.get("line"):
            summary, x = summary.replace(line, fields["line"]), {**x, "fields": fields}
        known.append(x)
    return {**run, "summary": roundup.again(summary)}, known


async def opening(app, r: Routine, run: dict, n: int, me: str = "I") -> str:
    """Who found it and when, and before that what came of a later time. `me`: how Vox is named by whoever says this."""
    store, now, word = Store.for_app(app), service.now_of(app), str(r.delivery.get("item_word") or "")
    task = await Tasks.for_app(app).by_key(handover.key_of(r.id, run["number"]))
    who = spoken.clean(r.owner) if task is not None and task.state == DONE else me                # it looked after nothing yet, or its worker was not there
    found = f"{who} found {spoken.counted(n, word)} {when(run['ended_at'], now, r)}."
    later = next((x for x in await store.history(r.id) if x["outcome"]), None)
    if later is None or later["number"] <= run["number"]:
        return found
    at = when(later["ended_at"], now, r)
    said = {NOTHING_NEW: f"The last look, {at}, found nothing new.", NETWORK_OFF: f"The last look was due {at}, and the web was turned off."}.get(later["outcome"], f"The last look, {at}, did not go well.")
    return f"{said} Before that, {found}"


async def tried(app) -> tuple[Routine, dict, list[dict]] | None:
    """The newest trial of the agent with finds, and its routine: what there is to speak of in its own chat while it looks after nothing yet.
    Vox never tells it."""
    for task in await Tasks.for_app(app).lately(ID):
        if task.shadow and task.result and task.result["items"] and (r := await Store.for_app(app).get(task.inputs["routine"]["id"])) is not None:
            return r, {"id": None, "number": None, "ended_at": task.ended_at, "summary": roundup.again(task.result["summary"])}, list(task.result["items"])
    return None


def when(at: datetime, now: datetime, r: Routine) -> str:
    return dialog._day(at, now, zone(r.zone))


async def begin(app, r: Routine, goal: str) -> str:
    """Hand over a look now. What is said at once; the finds come by themselves, and Vox says so."""
    if service.working(app, r.id):
        return f"{r.owner} is looking right now. I'll tell you when it's in."
    try:
        await service.research_now(app, r.id, announce=True, goal=goal)
    except ConflictError:
        return f"{r.owner} is looking right now. I'll tell you when it's in."
    log.info("scout: handed over id=%s own_goal=%s", r.id, bool(goal))
    return f"I've passed that to {r.owner}. It takes a few minutes, and I'll tell you when it's in."


async def found_last(app, r: Routine, me: str = "I") -> Told:
    last = await latest(app, r)
    if last is None:
        return Told(f"{r.owner} has found nothing yet.")
    run, items = last
    await service.seen(app, r.id, run["number"])
    return Told(await opening(app, r, run, len(items), me), items, run["summary"])


async def aloud(app, text: str, read) -> list[str] | None:
    kind, r = wants(text), None
    if kind is None or (r := await looked_after(app)) is None:
        return None
    if kind[0] == FIND:
        return [await begin(app, r, kind[1])]
    if await latest(app, r) is None:
        return [f"{spoken.clean(r.owner)} has found nothing new lately."]
    return await read(r.id, None)


# ── in Ask ───────────────────────────────────────────────────────────────────


async def _whose(app, thread: str | None) -> tuple[str | None, bool]:
    """(the agent that a conversation was begun with, whether it is one of a project)."""
    if thread is None:
        return None, False
    rows = await AskStore(app.state.store.pool)._all("SELECT agent_id::text AS agent, project_id IS NOT NULL AS inside FROM ask_runs WHERE thread_id = %s ORDER BY created_at, id LIMIT 1", (thread,))
    return (rows[0]["agent"], rows[0]["inside"]) if rows else (None, False)


async def typed(app, question, emit) -> dict | None:
    """The whole answer of a question that is the agent's, or None. Nothing is written before that is sure, so None leaves no trace."""
    from app.local.ask.scout import chat  # lazy: the chat uses this module

    act = question.act
    if act is not None and act.get("kind") != PROFILE or question.modality != TYPED:
        return None
    agent = await Agents.for_app(app).of_preset(ID)
    if agent is None:
        return None
    began_with, inside = await _whose(app, question.thread)
    whose = question.agent or began_with
    if whose == agent.id:
        talk = await chat.begin(app, agent, question)
        if talk is None:
            return None                         # a question that Ask answers, from the web, in the agent's manner
        return await _answer(app, question, emit, agent, talk)
    if act is not None or whose is not None or inside or question.project or question.files or question.sources or (kind := wants(question.text)) is None or (r := await looked_after(app)) is None:
        return None

    async def by_vox(_say) -> Told:
        return Told(await begin(app, r, kind[1])) if kind[0] == FIND else await found_last(app, r)
    return await _answer(app, question, emit, None, by_vox)


async def _answer(app, question, emit, agent: Agent | None, talk) -> dict:
    """Kept and shown like any answer of Ask (as ask/yes.py does): from here on it is answered here, also when something goes wrong."""
    store, start = AskStore(app.state.store.pool), time.monotonic()
    thread, project, _ = await store.begin(question.id, question.text, question.thread, (), agent=agent.id if agent else None)
    emit({"type": "started", "id": question.id, "threadId": thread})
    try:
        told = await talk(lambda words: emit({"type": "token", "text": words}))
    except Exception as exc:  # noqa: BLE001 - the question is on the screen, so the answer is an honest line
        log.warning("scout: an answer failed error=%s", type(exc).__name__)
        told = Told("Something went wrong on my side, and nothing was changed. Ask me again in a moment.")
    numbers, sources = research.cited(told.items)
    block = roundup.block(told.summary, told.items) if told.summary else None
    answer = "\n\n".join(x for x in (told.answer, facts.for_chat(told.summary, numbers) if told.summary else "") if x)
    blocks = answer_blocks.dumped([answer_blocks.Summary(text=told.answer), block]) if block is not None else []
    checks = {"answered": True, "claims": 0, "supported": 0, "unsupported": [], "unsure": [], "complete": True, "leftOut": 0, "byCode": True, "gapsChecked": True, "unchecked": 0}
    result = {"id": question.id, "threadId": thread, "question": question.text, "answer": answer, "sources": sources, "steps": [], "checks": checks, "gaps": [], "notices": [],
              "ms": int((time.monotonic() - start) * 1000), "blocks": blocks, "followUps": [], "pages": [], "workId": None, "projectId": project, "agentId": agent.id if agent else None,
              "intent": None, "ack": None, "card": None, "routineId": None}
    await store.save(question.id, result, "")
    if told.card is not None:
        await store.put_card(question.id, told.card)
    if blocks:
        emit({"type": "blocks", "blocks": blocks})
    emit({"type": "done", **result})
    if told.card is not None:
        result["card"] = cards.shown(told.card)
        emit({"type": "card", "card": result["card"]})
    return result


def remember(app, thread: str | None, key: str) -> None:
    held = _last(app)
    if thread and key:
        held.pop(thread, None)
        held[thread] = key
        for old in list(held)[:-LAST_FOR]:
            del held[old]


def _last(app) -> dict[str, str]:
    found = getattr(app.state, "scout_last", None)
    if found is None:
        found = app.state.scout_last = {}
    return found
