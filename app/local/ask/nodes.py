"""The six steps of the graph. Each takes the state and returns what changed.

Copied from Bookhound's agent/nodes.py (Apache License 2.0, see app/local/ask/__init__.py). Changed here:

  plan      is given what can be used now and what cannot, and why; code writes the sentence for the latter
  act       leaves room for what a second look finds, shares the places among the calls that are still to come, and
            keeps one of two passages that say the same
  reflect   one closed question for each part, and code decides: all covered, write; not covered, one search for that
            part; nothing new for it, a gap that the writer and the reader are told of
  write     "NOT_FOUND" never reaches the reader, and an answer about that word is kept; an answer that runs out of time
            ends at its last whole sentence
  verify    short sentences with a citation or a number are checked too, a list's count is compared by code, and a
            sentence that cites a cut passage is not called unsupported before its page was read
  all       a call of a model has what is left of the time, and no more

What takes the time is a model that writes 13 to 30 words a second. So code does what it can prove: which list a question
asks for and what is in it, the plan of a question that stands alone, a part whose words a passage has. A model is asked
for the rest, in short lines (lines.py), and reads the same passages from the same beginning in every step.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.local import assembled
from app.local.agents.models import ModelFailed
from app.local.ask import (
    claims,
    files,
    library,
    lines,
    offline,
    person,
    prompts,
    reasons,
    rules,
    seeks,
    tools,
    web_steps,
)
from app.local.ask import project as projects
from app.local.ask.answer import build, intents
from app.local.ask.claims import FENCE, split_claims
from app.local.ask.models import ANSWER_TOKENS, TASK, TIMED_OUT, Models
from app.local.ask.reasons import Notice
from app.local.ask.state import PartSeen, Plan, State
from app.local.ask.survey import OWN, Survey, elsewhere
from app.local.ask.tools.base import MOST_PASSAGES, Call, Look
from app.local.egress import gate
from app.local.observability import trace as traces

log = logging.getLogger("app.local.ask.nodes")

MAX_EVIDENCE = 14
# How many places may be filled after the first, the second and the third look. What a reflection finds missing always
# has room: a first look that filled everything would make the second one pointless.
CEILINGS = (9, 12, MAX_EVIDENCE)
MAX_SECONDS = 180
WRITE_S, CHECK_S = 60, 30       # kept free for writing and for checking when the search is slow
SUGGEST_S, SUGGEST_TOKENS = 20, 60      # the answer is on the page by then
FEWEST_S = 5                    # a call of a model with less than this would only fail
PASSAGES_CHARS = 20_000         # what all passages together may put before a model whose context is 8,000 tokens
PASSAGE_CHARS = 1_400           # of one, the same in every step: only then does the model server know them again

NOT_FOUND = "What I looked at does not answer this. I read the closest passages, and none of them cover it."
NOTHING = "I found nothing about this in what I looked at."
_BROKEN = (ModelFailed, ValueError)
_CHANGE = re.compile(r"^(?:(?:please|vox|hey|ok|okay|can you|could you|would you|will you|i want you to)[\s,]+)*"
                     r"(?:remind me (?:to|at|on|in|every)\b|"
                     r"(?:move|reschedule|shift|push|cancel|postpone|delay|bring|put)\s+my\s+(?:\d|noon|next\b|\w+\s+(?:to|until|by|back|forward|out)\b)|"
                     r"(?:push|move|bring|put)\s+(?:back|forward|off)\s+my\s+\w+|delay\s+my\s+\w+|"
                     r"(?:reply|respond|answer|write back|get back)\s+to\s+(?!(?:this|the|my)\s+question)|"
                     r"(?:add|create|set(?: up)?|schedule|book|delete|remove|cancel|send|move|reschedule|rename|mark|put|write)\b"
                     r"(?=.*\b(?:events?|meetings?|appointments?|reminders?|timers?|alarms?|to-?dos?|tasks?|calendar|calls?|interviews?|e-?mails?|messages?|lists?|promises?|notes?)\b))", re.I)


@dataclass
class Desk:
    """What the steps work with, beside the state: the tools, the models, and where they say what they do."""

    models: Models
    look: Look
    survey: Survey
    emit: Callable[[dict], None]
    clock: Callable[[], float] = time.monotonic
    early: dict[str, asyncio.Task] = field(default_factory=dict)    # tool -> a search for the question itself, begun before the plan
    about: person.AboutThePerson | None = None      # what the person told about themselves, looked up beside the first look
    notices: dict[tuple, Notice] = field(default_factory=dict)
    added: set[str] = field(default_factory=set)    # tools that code put into the plan
    counted: dict = field(default_factory=dict)     # what the step says of itself in the trace: counts and codes
    goes_on: bool = False       # what nothing here answers goes on to the web: then the first look is enough, and nobody waits for a "not found"

    def begin(self, text: str) -> None:
        """What is being done at this moment, for the line under the question."""
        self.emit({"type": "doing", "text": text})

    def step(self, name: str, text: str, **detail) -> None:
        self.emit({"type": "step", "name": name, "text": text, **detail})

    def tell(self, notice: Notice) -> None:
        """Said beside the answer, once for each source."""
        key = (notice.name or notice.code,)
        if key not in self.notices:
            self.notices[key] = notice
            self.emit({"type": "notice", "notice": notice.as_dict()})

    @property
    def wishes(self) -> tuple[str, str]:
        """What the person wrote for the project: before and after what the writer is asked. Empty outside a project."""
        return self.look.project.told() if self.look.project else ("", "")

    def read(self, evidence: list[dict]) -> str:
        """The passages as every step reads them. Long wishes take their room from the passages, in all steps alike: the
        beginning must be the same words each time, or the model server reads it again."""
        return _passages(evidence, PASSAGES_CHARS - len(self.wishes[0]))

    def left(self, s: State, keep: float = 0) -> float:
        return s["started"] + MAX_SECONDS - keep - self.clock()


def where(e: dict) -> str:
    """The name of a place as the models read it: one line, whatever a title says."""
    kind = {"book": "book", "document": "document", "recording": "recording", "conversation": "conversation",
            "calendar": "calendar", "todos": "to-do list", "memory": "remembered", "project_memory": "remembered in this project"}.get(e["kind"], e["kind"].replace("_", " "))
    return ", ".join(filter(None, (e["title"], f"page {e['page']}" if e["page"] else "", e["section"], e["locator"] if not e["page"] else "", kind)))


def _passages(evidence: list[dict], most: int = PASSAGES_CHARS) -> str:
    """A list is one place and is told whole: half a week of a calendar would be a wrong answer. Numbered in the order they
    were found, so what is found later is added at the end and the beginning stays as it was."""
    whole = [e for e in evidence if _whole(e)]
    limit = min(PASSAGE_CHARS, max(300, (most - sum(len(e["text"]) for e in whole)) // max(len(evidence) - len(whole), 1)))
    return "\n\n".join(f"[{i}] {where(e)}\n{e['text'] if _whole(e) else e['text'][:limit]}" for i, e in enumerate(evidence, 1))


def _whole(e: dict) -> bool:
    return "counts" in e or "beside" in e           # a list, or a remembered sentence


def _taken(evidence: list[dict]) -> int:
    """The places that are filled. What is remembered has its own beside them (Tool.beside)."""
    return sum("beside" not in e for e in evidence)


_FIX = "These statements are not supported by their citations. Fix or remove them, and write the whole answer again without a word about this note:"
_NOTE = re.compile(r"\n?[^\n]*(?:these statements are not supported by|your draft:|fix or remove them).*", re.I | re.S)


def without_note(text: str) -> str:
    """A small model sometimes writes the note about its draft at the end of the answer. It is ours, and nobody reads it."""
    return text[:m.start()].rstrip() if (m := _NOTE.search(text)) else text


# "What do my books say about memory?": the writer cannot see whose the passages are, and once said that they were not from the person's books.
THEIRS = re.compile(r"\bmy (?:own )?(books?|library|documents?|files|recordings|notes)\b", re.I)
_FROM_THEIRS = ("\nEvery numbered passage was found in the person's own {0}: what the passages say is what their {0} say. Tell the subject directly, as in \"Memory comes in three stages\", not how many {0} there are; name the title it is from where that helps, "
                "and never write that the texts, the sources or the {0} lack it or are somebody else's.")


def _task(step: str, about: str, **values: str) -> str:
    return f"{prompts.get(step, **values)}{TASK}{about}"


# ── plan ─────────────────────────────────────────────────────────────────────


def _search(survey: Survey, question: str) -> list[Call]:
    """The plan without a model: a search in what the person named, or in what is there."""
    named = {s.id for s in survey.named(question)}
    usable = survey.usable()
    picked = [n for n in usable if tools.TOOLS[n].source in named and not tools.TOOLS[n].alone and n != "read_pages"]
    if not picked and not named:
        picked = [n for n in usable if n in ("search_own", "search_passages")]
    return [Call(tool=n, why="find passages on the question", query=question[:300]) for n in picked[:4]]


def begin_early(d: Desk, question: str) -> None:
    """While a model plans, the places that hold text are searched for the question as it stands. What the plan asks of them
    in much the same words is there when it comes; what it does not ask for is not used. Held to its project a question has
    no other place here: they are not usable. The project itself is looked through whatever else is named."""
    begin_recall(d, question)
    named, usable = {x.id for x in d.survey.named(question)}, d.survey.usable()
    for tool in ("search_project", "search_own", "search_passages"):
        if tool in usable and (tool == "search_project" or named <= {tools.TOOLS[tool].source}):
            d.early[tool] = asyncio.create_task(tools.run(Call(tool=tool, query=question[:300], why="the question itself"), d.look, MOST_PASSAGES))


def begin_recall(d: Desk, question: str) -> None:
    """What the project remembers is looked up while the plan is made, by code or by a model: it is asked for in every session.
    Outside a project it is what the person told about themselves."""
    d.about = d.about or person.begin(d.look, d.survey, question)
    tool = "recall_project_memory"
    if tool in d.survey.usable() and tool not in d.early:
        d.early[tool] = asyncio.create_task(tools.run(Call(tool=tool, query=question[:300], why="the question itself"), d.look, tools.TOOLS[tool].beside))


def end_early(d: Desk) -> None:
    for task in (*d.early.values(), *filter(None, (d.about,))):
        task.cancel()


async def _planned(d: Desk, s: State, fallback: Plan) -> Plan:
    """The plan of a model. One that fails degrades to plain search."""
    q, survey = s["question"], d.survey
    begin_early(d, q)
    talk = "\n".join(f"Q: {h['question']}\nA: {h['answer'][:300]}" for h in s.get("history", [])[-2:])
    told = dict(zip(("tools", "unusable"), survey.told(), strict=True))
    about = "\n\n".join(filter(None, (f"The conversation so far:\n{talk}" if talk else "", f"Today is {d.look.now:%A, %d %B %Y}.", f"Question: {q}")))
    try:
        return lines.plan(await d.models.ask("plan", _task("plan", about, **told), timeout_s=d.left(s, WRITE_S + CHECK_S)), q)
    except _BROKEN as exc:
        log.warning("ask: the plan failed error=%s", getattr(exc, "code", type(exc).__name__))
        d.step("plan", "The planner did not answer, so I search directly")
        return fallback


def _by_code(d: Desk, q: str) -> Plan | None:
    """The plan of a question that stands alone: every place that holds text at once, for each of its parts."""
    found = rules.parts(q)
    can = [n for n in ("search_project", "search_own", "search_passages") if n in d.survey.usable()]
    if found is None or not can or d.survey.named(q):
        return None
    calls = [Call(tool=n, why=f"look for {part}"[:300], query=words[:300]) for n in can for part, words in found]
    return Plan.model_construct(question=q, simple=False, parts=[p for p, _ in found], calls=calls, elsewhere=[], changes=False)


_DAY_TOOLS = ("read_calendar", "read_reminders", "read_things", "read_promises")


async def plan(d: Desk, s: State) -> State:
    q, survey = s["question"], d.survey
    empty = {"parts": [q], "simple": True, "calls": [], "evidence": [], "notes": [], "rounds": 0, "revisions": 0, "fixed": None, "aims": [], "dry": [], "judged": [],
             "gaps": [], "unfinished": False, "rule": False}
    if d.look.routine is None and seeks.deed(q) in (seeks.TO_OTHERS, seeks.ON_THEIRS):
        return _only_reads(d, empty)            # nothing here can do it, and its words say something to somebody or of a thing of theirs: told at once, and searched nowhere, the web included
    if d.look.web:
        return await web_steps.plan(d, s, empty)
    if _CHANGE.search(q):
        return _only_reads(d, empty)
    if d.look.files:
        return files.plan(d, q, empty)
    if areas := intents.away(q, [x.id for x in survey.sources]):
        # Nothing stands in for a source that is not there: an inbox of to-dos is no mail.
        for name in areas:
            d.tell(reasons.no_connector(name))
        if intents.only_that(q):
            d.counted = {"of": "code"}
            d.step("plan", "That needs something that cannot be used now")
            return {**empty, "fixed": ""}
    if (day := rules.day(q)) and (calls := [Call(tool=t, query=day, why="read what the day has") for t in _DAY_TOOLS if t in survey.usable()]):
        d.counted = {"of": "code"}
        if (calendar := survey.of("read_calendar")) is not None and not calendar.usable:
            d.tell(calendar.notice())
        d.step("plan", "Looking at the whole day", parts=[q])
        return {**empty, "calls": calls, "rule": True}
    if (wanted := rules.lists(q) or rules.records(q)) is not None and wanted.call.tool in survey.usable():
        d.counted = {"of": "code"}
        d.step("plan", "Your library can tell that" if wanted.call.tool == "ask_library" else "A list answers this" if wanted.whole else "Looking in one list for this", parts=[q])
        if not wanted.whole and wanted.call.tool != "ask_library":
            begin_recall(d, q)
        # A list is the whole answer in a project too. A question about something in it may be answered by the project.
        return {**empty, "calls": [wanted.call] if wanted.whole else _project_first(d, q, [wanted.call]), "rule": wanted.whole}
    begin_recall(d, q)
    calls = _search(survey, q)
    fallback = Plan.model_construct(question=q, simple=True, parts=[q], calls=calls, elsewhere=[], changes=False)
    can, cannot = survey.usable(), survey.unusable()
    if d.models.offline:
        pieces = [p.strip(" ?") for p in re.split(r"\?\s+|;|\band (?=how|what|why|when)", q) if len(p.split()) > 2]
        p = fallback if len(pieces) < 2 else Plan.model_construct(
            question=q, simple=False, parts=pieces[:5], elsewhere=[], changes=False,
            calls=[c.model_copy(update={"why": x[:60], "query": x}) for x in pieces for c in calls][:4])
    elif (p := _by_code(d, q)) is not None:
        d.counted = {"of": "code"}
    else:
        d.counted = {"of": "model"}
        p = await _planned(d, s, fallback)
    if p.changes and not q.rstrip().endswith("?"):
        return _only_reads(d, empty)

    # What cannot be used is told by code. A model that names another tool in its place does not get its way.
    asked = [c for c in p.calls if c.tool in can]
    away = [cannot.get(c.tool) or survey.of(c.tool) for c in p.calls if c.tool not in can]
    missing = {x.id: x for x in away if x is not None and not x.usable}
    named = survey.named(q)
    overlooked = [x for x in survey.sources if not x.usable and x.id not in missing and (x.id in survey.only or not survey.only and x in named)]
    nowhere = elsewhere(q, p.elsewhere)
    for source in (*missing.values(), *overlooked):
        d.tell(source.notice())
    for name in nowhere:
        d.tell(reasons.no_connector(name))
    if (overlooked or nowhere) and not missing and not any(x.usable for x in named):
        asked = []                      # the person named one place, and it is not there: no other one stands in for it
    if not asked and not d.notices:
        asked = calls
    # A calendar or a list is asked for by name; a search in books may as well be answered by what the person keeps.
    if asked and not d.notices and not named and "search_own" in can and {tools.TOOLS[c.tool].source for c in asked} <= {"book_library", "earlier_questions"}:
        d.added.add("search_own")
        # It costs nothing and finds little that does not fit, so it goes first and leaves its room to the others.
        asked = [Call(tool="search_own", why="look through what you keep", query=p.question[:300]), *asked]
    if asked and "search_passages" in can and any(tools.TOOLS[c.tool].alone for c in asked) and all(tools.TOOLS[c.tool].alone or c.tool == "search_own" for c in asked):
        # Titles, chapters and earlier answers are no evidence: a look at only those would leave the first round with nothing.
        asked = [*asked, Call(tool="search_passages", why="find passages on the question", query=p.question[:300])]
    if asked or not d.notices:
        asked = _project_first(d, p.question, asked)
    if not asked:
        d.step("plan", "That needs something that cannot be used now")
    else:
        d.step("plan", "One search should answer this" if len(p.parts) < 2 else f"Split into {len(p.parts)} parts", parts=p.parts)
    return {**empty, "question": p.question, "simple": p.simple, "parts": p.parts, "calls": asked, "fixed": None if asked else ""}


def _project_first(d: Desk, question: str, calls: list[Call]) -> list[Call]:
    """A session looks in its own project first, whoever made the plan. Outside a project nothing changes."""
    if "search_project" not in d.survey.usable():
        return calls
    d.added |= {"recall_project_memory", "search_project"}
    inside = [c for c in calls if c.tool == "search_project"] or [Call(tool="search_project", why="look through this project", query=question[:300])]
    recall = Call(tool="recall_project_memory", why="look at what is remembered", query=question[:300])
    return [recall, *inside, *(c for c in calls if c.tool not in ("search_project", "recall_project_memory"))]


def _only_reads(d: Desk, empty: dict) -> State:
    d.tell(Notice("only_reads", reasons.ONLY_READS))
    d.step("plan", "That asks for a change")
    return {**empty, "fixed": ""}


# ── act ──────────────────────────────────────────────────────────────────────


def _same(e: dict) -> tuple:
    return e["kind"], e["key"], e["page"], e["text"][:80]


def _place(evidence: list[dict], found: list[dict], most: int, question: str) -> list[dict]:
    """Puts what is new in the evidence, `most` at most, and returns it. Of two that say the same the better stays."""
    fresh: list[dict] = []
    for e in found:
        if len(fresh) >= most:
            break
        twin = next((n for n, x in enumerate(evidence) if _same(x) == _same(e) or claims.near_copy(x["text"], e["text"])), None)
        if twin is None:
            evidence.append(e)
            fresh.append(e)
        elif claims.better_copy(e, evidence[twin], question):
            evidence[twin] = e
    return fresh


def free(s: State) -> int:
    """How many places the next look may fill."""
    room = MAX_EVIDENCE if s["simple"] and not s["rounds"] else CEILINGS[min(s["rounds"], len(CEILINGS) - 1)]
    return room - _taken(s["evidence"])


async def act(d: Desk, s: State) -> State:
    evidence, notes, dry = list(s["evidence"]), list(s["notes"]), list(s["dry"])
    room = free(s) + _taken(evidence)
    tried = [(tool, set(offline.terms(q))) for tool, q in s.get("tried", [])]
    aims, done = s["aims"] or [None] * len(s["calls"]), []

    async def look(call: Call, share: int) -> tools.Found:
        ready = d.early.pop(call.tool, None)
        if ready is not None and tools.TOOLS[call.tool].beside or ready is not None and offline.overlap(call.query, s["question"] + " " + d.look.question) >= 0.5:
            return await ready
        if ready is not None:
            ready.cancel()
        return await tools.run(call, d.look, share)

    def place(n: int, call: Call, share: int, found: tools.Found) -> None:
        tool, fresh = tools.TOOLS[call.tool], _place(evidence, found[0], share, f"{d.look.question} {s['question']}")
        if aims[n] is not None and not fresh:
            dry.append(aims[n])
        done.append((tool.name, call.query))
        notes.append(f"{call.tool}({call.query or call.document_id}): {found[1]}")
        d.step("act", found[1] if tool.beside else call.why, tool=call.tool, doing=tool.doing, query=call.query, found=len(fresh),
               places=[{"kind": k, "title": t} for k, t in {(e["kind"], e["title"]): None for e in fresh}])

    wanted = []
    for n, call in enumerate(s["calls"]):
        words, tool = set(offline.terms(call.query)), tools.TOOLS[call.tool]
        if _tried(tool.name, words, tried):
            notes.append(f"{call.tool}({call.query}): skipped, too close to an earlier query. Use different words")
            continue
        tried.append((tool.name, words))
        wanted.append((n, call))
    what = list(dict.fromkeys(tools.TOOLS[c.tool].doing for _, c in wanted))[:3]
    d.begin(" and ".join(x if k == 0 else x[:1].lower() + x[1:] for k, x in enumerate(what)) or "Looking")
    # What costs nothing goes first, and what it leaves goes to the others, which are asked side by side.
    free_ones = [x for x in wanted if tools.TOOLS[x[1].tool].source in (files.SOURCE, projects.ONLY, "own", *OWN)]
    paid = [x for x in wanted if x not in free_ones]
    for n, call in [x for x in free_ones if tools.TOOLS[x[1].tool].beside]:
        place(n, call, tools.TOOLS[call.tool].beside, await look(call, tools.TOOLS[call.tool].beside))
    free_ones, wanted = ([x for x in some if not tools.TOOLS[x[1].tool].beside] for some in (free_ones, wanted))
    for k, (n, call) in enumerate(free_ones):
        left, share = room - _taken(evidence), -(-(room - _taken(evidence)) // (len(wanted) - k))
        if tools.TOOLS[call.tool].source == projects.ONLY:      # the project comes first, and never takes all of it
            share = max(share, -(-left // (2 * sum(tools.TOOLS[c.tool].source == projects.ONLY for _, c in free_ones[k:]))))
        if (share := min(MOST_PASSAGES, share)) > 0:
            place(n, call, share, await look(call, MOST_PASSAGES))      # what is there already takes none of its places
    left, sharing, asked = room - _taken(evidence), sum(not tools.TOOLS[c.tool].alone for _, c in paid), []
    for n, call in paid:
        alone = tools.TOOLS[call.tool].alone
        share = 1 if alone else min(MOST_PASSAGES, -(-left // max(sharing, 1)))
        if share < 1:
            notes.append(f"{call.tool}({call.query}): skipped, there is no room left")
            continue
        if not alone:
            left, sharing = left - share, sharing - 1
        asked.append((n, call, share))
    for (n, call, share), found in zip(asked, await asyncio.gather(*(look(call, share) for _, call, share in asked)), strict=True):
        place(n, call, share, found)
    for key, code in d.look.failed.items():
        source, _, part = key.partition("/")
        if (known := next((x for x in d.survey.sources if x.id == source), None)) is not None:
            d.tell(known.notice(code, part))
    for code, text in d.look.told:
        d.tell(Notice(code, text))
    about, d.about = d.about, None
    if about is not None and (told := about.take()) and s["calls"] and (evidence or not d.look.failed):      # it never stands in for what could not be used
        if fresh := _place(evidence, told, person.MOST, f"{d.look.question} {s['question']}"):
            d.emit({"type": "step", "name": "act", **person.step(fresh)})
    d.counted = {"items": len(evidence)}
    d.emit({"type": "sources", "sources": sources_of(evidence)})
    after = {"evidence": evidence, "notes": notes, "dry": sorted(set(dry)), "rounds": s["rounds"] + 1, "tried": s.get("tried", []) + done}
    if not evidence and d.look.failed and not _looked(d, after):
        after["fixed"] = web_steps.not_recorded(d)             # all that the plan asked for could not be used: that is the answer, and nothing stands in for it
    if s["rule"]:                       # the passages of a book have no answer in them: those a writer reads
        after |= {"rule": bool(evidence) and all("answer" in e for e in evidence), "judged": list(range(len(s["parts"])))}
    return after


def _tried(tool: str, words: set[str], tried: list[tuple[str, set[str]]]) -> bool:
    return bool(words) and any(tool == t and w and len(words & w) / len(words | w) > 0.8 for t, w in tried)


# ── reflect ──────────────────────────────────────────────────────────────────


def _has_its_words(part: str, evidence: list[dict]) -> list[int]:
    """The places that have most of a part's words. Then a model has nothing to add: what it was asked is whether something
    is there, and whether that answers is judged when the answer is checked."""
    words = " ".join(w for w in offline.terms(part) if w not in _ASKING)
    return [i for i, e in enumerate(evidence, 1) if len(words.split()) > 1 and _tells(e) and offline.overlap(words, f"{e['title']} {e['section']} {e['text']}") >= HAS_WORDS]


def _tells(e: dict) -> bool:
    """An open question has every word of the part and no answer to it. And what VoxScribe noted by itself counts only
    when it says so in its own text, so that whoever reads "covered" reads the mark as well."""
    return not e["ref"].get("open") and (not e["ref"].get("inferred") or projects.NOT_CONFIRMED in e["text"])


HAS_WORDS = 0.6
_ASKING = frozenset("did was were has have had many much it they one use them there get go any some".split())


async def _seen(d: Desk, s: State, asked: list[int]) -> dict[int, PartSeen] | None:
    """For each part that nobody judged yet: is it covered, and by what? None: the check did not finish."""
    parts, evidence = s["parts"], s["evidence"]
    if not evidence:
        return {}
    if d.models.offline:
        text = " ".join(e["text"] for e in evidence)
        return {i: PartSeen(part=i + 1, covered=offline.overlap(parts[i], text) >= 0.5, passages=[1]) for i in asked}
    seen = {i: PartSeen(part=i + 1, covered=True, passages=found) for i in asked if (found := _has_its_words(parts[i], evidence))}
    if not (open_ := [i for i in asked if i not in seen]):
        d.counted["of"] = "code"
        return seen
    d.counted["of"] = "model"
    if (left := d.left(s, WRITE_S + CHECK_S)) < FEWEST_S:
        return None
    d.begin("Checking what is still missing")
    hints = [n for n in s["notes"] if n.startswith(("recall_answers", "search_library", "get_outline"))]
    about = ("Notes, which are no passages:\n" + "\n".join(hints)[:1500] + "\n\n" if hints else "") + f"Question: {s['question']}\n\nParts:\n" + "\n".join(f"{i + 1}. {parts[i]}" for i in open_)
    try:
        said = lines.parts_seen(await d.models.ask("reflect", _task("reflect", about), passages=d.read(evidence), timeout_s=left, most=120), [i + 1 for i in open_])
    except _BROKEN as exc:
        log.warning("ask: the check for gaps failed error=%s", getattr(exc, "code", type(exc).__name__))
        return None
    return seen | {n - 1: p for n, p in said.items()}


async def reflect(d: Desk, s: State) -> State:
    parts = s["parts"]
    asked = [i for i in range(len(parts)) if i not in s["dry"] and i not in s["judged"]]
    seen = await _seen(d, s, asked)
    judged = sorted({*s["judged"], *asked})     # each part once: after a search of its own the writer sees for itself
    if seen is None:                    # it is told, and never passed off as "enough"
        d.counted |= {"decision": "unfinished", "items": len(asked)}
        d.step("reflect", "The check for gaps did not finish", done=False)
        return {"calls": [], "aims": [], "unfinished": True, "judged": judged}
    n = len(s["evidence"])
    lacking = [i for i in asked if not (i in seen and seen[i].covered and any(1 <= r <= n for r in seen[i].passages))]
    d.counted |= {"decision": "gaps" if lacking else "enough", "items": len(asked), "found": len(asked) - len(lacking)}
    if d.goes_on and len(lacking) == len(parts):
        d.step("reflect", "Nothing you keep answers this", missing=len(lacking))
        return {"calls": [], "aims": [], "judged": judged, "unfinished": False, "fixed": ""}
    tried, dry, calls, aims = [(t, set(offline.terms(q))) for t, q in s.get("tried", [])], list(s["dry"]), [], []
    for i in lacking:
        call = _look_for(d, parts[i], seen.get(i), tried) if len(calls) < min(MOST_CALLS_AGAIN, free(s)) else None
        if call is None and len(calls) < min(MOST_CALLS_AGAIN, free(s)):
            dry.append(i)               # there is nowhere left to look, and no other words
        if call is not None:
            calls.append(call)
            aims.append(i)
            tried.append((call.tool, set(offline.terms(call.query))))
    d.step("reflect", "Enough to write" if not lacking else "Still missing: " + ", ".join(parts[i] for i in lacking), missing=len(lacking))
    return {"calls": calls, "aims": aims, "dry": sorted(set(dry)), "judged": judged, "unfinished": False}


MOST_CALLS_AGAIN = 3


def _look_for(d: Desk, part: str, seen: PartSeen | None, tried: list) -> Call | None:
    """One search for exactly this part: the model's words where it says, else the part's own words where most is."""
    can = [n for n in d.survey.usable() if d.look.why_not(tools.TOOLS[n]) is None and not tools.TOOLS[n].alone and not tools.TOOLS[n].beside and n != "read_pages"]
    for words in filter(None, (seen.search.strip() if seen else "", part[:300])):
        for tool in dict.fromkeys([*(n for n in ("search_project", "search_passages", "search_own") if n in can), *can[:1]]):
            if not _tried(tool, set(offline.terms(words)), tried):
                return Call(tool=tool, why=f"look for {part}"[:300], query=words)
    return None


# ── write ────────────────────────────────────────────────────────────────────


async def write(d: Desk, s: State) -> State:
    if s.get("fixed") is not None:
        return {"answer": s["fixed"], "cut": False}
    critique = s.get("checks", {}).get("unsupported", [])
    if s["rule"] and s["evidence"] and rules.day(s["question"]):
        d.step("write", "Putting the day together")
        return {"answer": build.day(s["evidence"], s["question"], d.look.now), "cut": False}
    if s["rule"] and len(s["evidence"]) == 1 and "answer" in s["evidence"][0]:
        d.step("write", "Reading out the list")
        return {"answer": s["evidence"][0]["answer"], "cut": False}
    d.step("write", "Revising unsupported statements" if critique else "Writing from the passages")
    if not s["evidence"] or d.look.web and web_steps.nothing(d, s):
        return {"answer": web_steps.nothing(d, s) if d.look.web else NOTHING, "cut": False}
    if d.models.offline:
        gaps = [s["parts"][i] for i in s["dry"]]
        answer = offline.write(s["question"], [e["text"] for e in s["evidence"]])
        return {"answer": answer or NOT_FOUND, "cut": False, "gaps": gaps if answer and len(gaps) < len(s["parts"]) else []}
    gaps = [s["parts"][i] for i in s["dry"]]
    gaps = gaps if len(gaps) < len(s["parts"]) else []          # all of them: then the writer judges for itself
    subject = any(claims.MARKER in e["text"] for e in s["evidence"])
    wishes, still = d.wishes
    step = web_steps.writer(d.look) if d.look.web else "write"
    prompt = f"Question: {web_steps.asked(d.look) if d.look.web else d.look.asks[-1] if d.look.asks else s['question']}\n\nToday is {d.look.now:%A, %d %B %Y}."
    prompt += "\nWrite about the subject, never about the passages." + (_OTHER_BOOKS if any(code == "other_books" for code, _ in d.look.told) else "")
    if (kept := THEIRS.search(s["question"])) and not d.look.web and any(e["kind"] in ("book", "document", "recording") for e in s["evidence"]):
        prompt += _FROM_THEIRS.format(kept[1].lower())
    prompt += f"\n\n{wishes}" if wishes else ""
    if gaps:
        prompt += f"\n\n{_LEAVE_OUT}\n" + "\n".join(f"- {g}" for g in gaps)
    elif len(s["parts"]) > 1:
        prompt += "\n\nIts parts:\n" + "\n".join(f"{i}. {p}" for i, p in enumerate(s["parts"], 1)) + f"\n{_LAST_LINE}"
    if d.look.soon:
        prompt += f"\n\n{web_steps.SOON}"
    if critique:
        prompt += f"\n\nYour draft:\n{s['answer']}\n\n{_FIX}\n" + "\n".join(f"- {c['text']} ({c['reason']})" for c in critique)
    if still:
        prompt += f"\n\n{still}"
    text, shown, cut = "", 0, False
    quick = _quick(d)
    d.emit({"type": "reset"})
    try:
        async for t in d.models.stream(step, _task(step, prompt), passages=d.read(s["evidence"]), timeout_s=max(FEWEST_S, d.left(s, CHECK_S)),
                                       most=web_steps.SOON_TOKENS if d.look.soon else web_steps.WEB_ANSWER_TOKENS if quick else ANSWER_TOKENS):
            text += t
            if len(now := claims.showable(without_note(text), a_subject=subject)) > shown:
                d.emit({"type": "token", "text": now[shown:]})
                shown = len(now)
    except ModelFailed as exc:
        if critique:
            return {"kept": True}
        if exc.code != TIMED_OUT or not (text := claims.whole_sentences(text)):
            raise
        cut = True
        d.tell(Notice("time", reasons.OUT_OF_TIME))
    text = without_note(text)
    if d.look.web:
        if quick and d.models.stopped_by_limit:          # cut by the token limit: the sentence it was in is left out
            text = claims.whole_sentences(text)
        text = web_steps.tidy(text)
    if claims.found_nothing(text):
        return {"answer": web_steps.NOTHING_NEW if d.look.routine is not None else NOT_FOUND, "cut": False, "gaps": []}
    text, numbers, names = claims.without_last_line(text, a_subject=subject)
    gaps += [s["parts"][n - 1] for n in numbers if 0 < n <= len(s["parts"])] if len(set(numbers)) < len(s["parts"]) else []
    answer, labels = claims.without_marker(claims.without_note(text, gaps), a_subject=subject)
    answer, unsaid = claims.without_passages(claims.without_promises(claims.citations_last(answer)))
    answer = claims.no_marker(answer, a_subject=subject)
    if assembled.on(d.look.app):
        answer = claims.as_read(answer)
    labels += names + unsaid
    if not answer:
        return {"kept": True} if critique and not (numbers or names) else {"answer": NOT_FOUND, "cut": False, "gaps": []}
    # What the writer found no answer for, in the words of the plan where it is one of its parts.
    for label in labels:
        part = max(s["parts"], key=lambda p: offline.overlap(label, p), default="")
        gaps.append(part if offline.overlap(label, part) >= 0.5 else label[:120])
    return {"answer": answer, "cut": cut, "gaps": list(dict.fromkeys(gaps))}


# Told to the writer, not to the reader: claims.without_note takes it out where a model repeats it.
_LAST_LINE = f"If the passages say nothing about a part, write nothing about it, and end with a last line {claims.MARKER}: and the numbers of those parts."
_OTHER_BOOKS = " The book that was asked about says nothing of this, and the reader is told so. These are other books: name each one that you use."
_LEAVE_OUT = "The reader is already told that these parts were not found. Say nothing about them:"


def _quick(d: Desk) -> bool:
    """A question of Ask on the web: a shorter answer, written from fewer passages, each statement checked by the ones it cites."""
    return d.look.web and d.look.routine is None


def _looked(d: Desk, s: State) -> bool:
    """Whether any place of the plan could be searched, though it had nothing. What code added does not count: that it had
    nothing says little when the one that was asked for could not be used."""
    return any(d.look.why_not(tools.TOOLS[tool]) is None for tool, _ in s.get("tried", []) if tool not in d.added)


# ── verify ───────────────────────────────────────────────────────────────────


async def _check_with_llm(d: Desk, s: State, to_check: list[tuple[int, dict]], passages: str | None = None) -> bool:
    """Fills in the verdicts, all in one call. Returns False when any claim was left unjudged."""
    if (left := d.left(s)) < FEWEST_S:
        return False
    d.begin("Checking each statement")
    about = "Claims:\n" + "\n".join(f"{n}. {c['text']} {''.join(f'[{r}]' for r in c['refs'])}" for n, (_, c) in enumerate(to_check, 1))
    try:
        said = lines.verdicts(await d.models.ask("verify", _task("verify", about), passages=passages or d.read(s["evidence"]), timeout_s=left, most=40 + 25 * len(to_check)))
    except _BROKEN as exc:
        log.warning("ask: the check failed error=%s", getattr(exc, "code", type(exc).__name__))
        return False  # reported to the reader, never passed off as a pass
    for n, (_, c) in enumerate(to_check, 1):
        if n in said:
            c["ok"], c["reason"] = said[n].supported, "" if said[n].supported else said[n].reason or "the passage does not say so"
    return all(n in said for n in range(1, len(to_check) + 1))


def _cited(evidence: list[dict], checked: list[tuple[int, dict]]) -> str:
    """Only the places that these sentences cite, each with as much as a page has."""
    used = sorted({r for _, c in checked for r in c["refs"]})
    limit = min(library.PAGE_MOST, PASSAGES_CHARS // max(len(used), 1))
    return "\n\n".join(f"[{r}] {where(evidence[r - 1])}\n{evidence[r - 1]['text'][:limit]}" for r in used)


NOT_FULLY = "its passage was cut and the page could not be read, so it could not be checked fully"


async def _read_what_was_cut(d: Desk, s: State, checked: list[tuple[int, dict]]) -> None:
    """A search gives the first part of a passage. A sentence that this part does not back may be backed by the rest, so
    the page is read before the sentence is judged, and judged again by what the reader sees when they open it."""
    evidence = s["evidence"]
    doubted = [(i, c) for i, c in checked if not c["ok"] and any(evidence[r - 1].get("cut") for r in c["refs"])]
    if not doubted:
        return
    for r in sorted({r for _, c in doubted for r in c["refs"] if evidence[r - 1].get("cut")}):
        e = evidence[r - 1]
        if (page := await library.page_for_check(d.look, e["ref"]["documentId"], e["page"])) is not None:
            evidence[r - 1] = {**e, "text": page, "cut": False}
    again = [(i, c) for i, c in doubted if not any(evidence[r - 1].get("cut") for r in c["refs"])]
    d.counted["tries"] = len(again)
    judged = await _check_with_llm(d, s, again, _cited(evidence, again)) if again else True
    for i, c in doubted:
        if (i, c) not in again or not judged:
            c["ok"], c["unsure"], c["reason"] = False, True, NOT_FULLY


async def verify(d: Desk, s: State) -> State:
    """Three checks, cheapest first: citations exist, sentences are cited, cited passages support the claim."""
    if s.get("kept"):                   # the second draft was not finished: the first one and its checks stand
        return {"checked": d.clock(), "revisions": s["revisions"] + 1}
    if s.get("fixed") is not None or s["answer"] in (NOT_FOUND, NOTHING, web_steps.NOTHING, web_steps.NOTHING_NEW, web_steps.NOT_LOOKED, gate.LINE, ""):
        return {"checks": {"answered": False, "claims": 0, "unsupported": []}, "checked": d.clock()}
    if s["rule"]:                       # code wrote each line from the entry it cites, and counted them
        n = len(split_claims(s["answer"]))
        d.counted |= {"of": "code", "cases": n, "passed": n}
        d.step("verify", "Read from the list itself")
        return {"checks": {"answered": True, "claims": n, "supported": n, "unsupported": [], "unsure": [], "complete": True, "unchecked": 0, "gapsChecked": True, "byCode": True, "rest": s["evidence"][0].get("rest")},
                "checked": d.clock(), "revisions": s["revisions"] + 1}
    s = {**s, "evidence": list(s["evidence"])}
    evidence, short = s["evidence"], []
    found, n = split_claims(s["answer"], short), len(evidence)
    if assembled.on(d.look.app):        # what the writer says about its own answer is no claim: nothing is cited for it, and nothing has to be
        short += [c["text"] for c in found if not c["refs"] and claims.is_meta(c["text"])]
        found = [c for c in found if c["refs"] or not claims.is_meta(c["text"])]
    if d.look.web:
        web_steps.cite_the_short_version(s["answer"], found)
    for c in found:
        c["ok"], c["reason"] = True, ""
        if any(not 1 <= r <= n for r in c["refs"]):
            c["ok"], c["reason"] = False, "cites a passage that does not exist"
        elif not c["refs"]:
            c["ok"], c["reason"] = False, "has no citation"
        elif (counts := [x for r in c["refs"] for x in evidence[r - 1].get("counts", ())]) and claims.wrong_count(c["text"], counts):
            c["ok"], c["reason"] = False, "the list it cites has another number of entries"
    to_check = [(i, c) for i, c in enumerate(found) if c["ok"]]
    checked = True
    if to_check and d.models.offline:
        for _, c in to_check:
            c["ok"] = offline.overlap(c["text"], " ".join(where(evidence[r - 1]) + " " + evidence[r - 1]["text"] for r in c["refs"])) >= 0.6
            c["reason"] = "" if c["ok"] else "wording not found in the passage"
    elif to_check:
        checked = await _check_with_llm(d, s, to_check, _cited(evidence, to_check) if _quick(d) else None)
        await _read_what_was_cut(d, s, to_check)
    # Code has no citation of its own. It has to be in the passages, or the reader is told that it is not.
    everything = " ".join(e["text"] for e in evidence)
    for code in filter(str.strip, FENCE.findall(s["answer"])):
        ok = offline.overlap(code, everything) >= 0.7
        found.append({"text": f"Code: {code.strip().splitlines()[0][:80]}", "refs": [], "ok": ok, "reason": "" if ok else "this code is not in the passages"})
    unsure = [c for c in found if c.pop("unsure", False)]
    bad = [c for c in found if not c["ok"] and c not in unsure]
    good = len(found) - len(bad) - len(unsure)
    checks = {"answered": True, "claims": len(found), "supported": good, "unsupported": bad, "unsure": unsure, "complete": checked,
              "unchecked": len(short), "gapsChecked": not s.get("unfinished", False)}
    answer = s["answer"]
    if d.look.web and bad and good and (left := web_steps.without(answer, bad)):
        answer, checks = left, checks | {"claims": good + len(unsure), "unsupported": [], "leftOut": len(bad)}
    d.counted |= {"cases": len(found), "passed": good, "failed": len(bad), "decision": "complete" if checked else "unfinished"}
    d.step("verify", f"{good} of {len(found)} backed by what they cite" if checked else "The support check did not finish")
    return {"checks": checks, "checked": d.clock(), "revisions": s["revisions"] + 1, "evidence": evidence, "answer": answer}


# ── suggest ──────────────────────────────────────────────────────────────────


async def suggest(d: Desk, s: State) -> State:
    """Up to three questions to ask next. The answer is saved and shown before this runs, so a failure here costs nothing else."""
    try:
        found = lines.questions(await d.models.ask("suggest", _task("suggest", f"Question: {s['question']}\n\nAnswer:\n{s['answer']}"), passages=d.read(s["evidence"]),
                                                   timeout_s=SUGGEST_S, most=SUGGEST_TOKENS, patient=False))
    except _BROKEN as exc:
        log.info("ask: no suggestions reason=%s", getattr(exc, "code", type(exc).__name__))
        return {}
    # A suggestion must be about what was found, and must not ask the same thing twice.
    everything, asked, keep = " ".join(e["title"] + " " + e["text"] for e in s["evidence"]), [set(offline.terms(s["question"]))], []
    about = set(offline.terms(s["question"])) if assembled.on(d.look.app) else None      # it has to go on with this question: else there is none
    for q in (" ".join(x.split()) for x in found):
        words = set(offline.terms(q))
        if about is not None and (not words & about or offline.overlap(q, f"{s['question']} {s['answer']}") < 0.5):
            continue
        if not words or not q.endswith("?") or len(q) > 120 or offline.overlap(q, everything) < 0.6 or any(len(words & a) / len(words | a) > 0.7 for a in asked):
            continue
        asked.append(words)
        keep.append(q)
    if keep:
        d.step("suggest", "Questions to ask next", questions=keep[:3])
    return {}


def sources_of(evidence: list[dict]) -> list[dict]:
    """What a citation shows and what opens it. Never the passage: it is read again when it is opened."""
    return [{"n": i, "kind": e["kind"], "source": e["source"], "title": e["title"], "page": e["page"], "section": e["section"],
             "locator": e["locator"], "docType": e["doc_type"], "ref": e["ref"]} for i, e in enumerate(evidence, 1)]


STEPS = {"plan": plan, "act": act, "reflect": reflect, "write": write, "verify": verify, "suggest": suggest}


def traced(name: str, step):
    """The step with its place in the trace: how long it took and how it ended, and no word of anybody."""
    async def taken(d: Desk, s: State) -> State:
        trace, began, how = traces.current(), traces.now_ms(), "ok"
        d.counted = {}
        try:
            return {**await step(d, s), "at": name}
        except BaseException as exc:
            how = "stopped" if type(exc).__name__ == "CancelledError" else "failed"
            raise
        finally:
            if trace is not None:
                trace.add("step", name=name, since_ms=began, status=how, **d.counted)
    return taken
