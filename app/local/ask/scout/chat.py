"""A chat with Career Scout: a small graph of its own, on the plumbing of Ask (docs/career-scout.md).

    route -> results       what it found last; more on one find with the words of its page; save, skip, applied, more like this
          -> preferences   "no crypto companies": read back on a card, and kept only after a yes. "what have you learned?"
          -> look          a time of its routine, now
          -> outreach      a first version of a note for one find. It is never sent
          -> company       None: Ask looks at the web for that one company, in the agent's manner, as for any question

`route` is by rule. A model writes only a note and the answer to an open question about the finds, from what was stored of them. What fits no
way is None, and Ask answers it. "Remember that I ..." in this chat is a preference of this agent and is not kept by Vox.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypedDict

from app.local import graph_library
from app.local.agents.models import ModelFailed
from app.local.ask import cards, draft, offline, prompts
from app.local.ask import talk as talking
from app.local.ask.models import TASK, Models
from app.local.ask.personal.store import Agent
from app.local.ask.routines import dialog, facts, research, roundup
from app.local.ask.routines import service as routines
from app.local.ask.routines.store import Routine
from app.local.ask.scout import desk, learning
from app.local.ask.scout import profile as p
from app.local.ask.scout.desk import Told
from app.local.ask.scout.judge import NAMES

RESULTS, PREFERENCES, LOOK, OUTREACH = "results", "preferences", "look", "outreach"
ANSWER_S = 45
_LEADIN = re.compile(r"^(?:(?:please|remember|note|and|also|ok|okay|yes|from now on|in future|that)[\s,:]+)+", re.I)
_DRAFT = re.compile(r"\b(?:draft|write|compose|prepare)\b.*\b(?:intro\w*|note|message|outreach|e-?mail|letter|application|answer|reply)\b|\breach out\b", re.I)
_LEARNED = re.compile(r"\bwhat (?:have|did) you learn\w*\b|\bwhat do you (?:look|know|search) (?:for|about)\b|\bmy preferences\b|\byour profile of me\b", re.I)
_REMEMBER = re.compile(r"^(?:please )?(?:remember|note|forget)\b", re.I)
_BACK = re.compile(r"\b(?:go|roll|change) back to version (\d{1,4})\b", re.I)
_COMPANY = re.compile(r"\b(?:research|look into|find out about|dig into|what does)\b", re.I)
_LATEST = re.compile(r"\bwhat (?:did|have) you (?:find|found|get|bring)\b|\b(?:show|give|tell) me (?:the |your |all )?(?:results?|roles?|finds?|latest|list)\b|\b(?:latest|new|any) (?:results?|roles?|finds?|jobs?|postings?)\b|\banything new\b", re.I)
_LOOK = re.compile(r"^(?:please |can you |could you )?(?:look|search|check|find|run)\b(?!.*\b(?:into|did|company)\b)", re.I)
_MARKS = ((learning.APPLIED, re.compile(r"\bi(?:'ve| have)? (?:just )?applied\b", re.I)), (learning.MORE, re.compile(r"\bmore (?:roles? |jobs? |ones? )?like\b", re.I)),
          (learning.SKIP, re.compile(r"\b(?:skip|not interested in|not for me|pass on|drop)\b", re.I)), (learning.SAVE, re.compile(r"\b(?:save|keep|bookmark|shortlist)\b", re.I)))
_WHY = re.compile(r"\bwhy\b", re.I)
_MORE = re.compile(r"\b(?:more (?:about|on)|tell me (?:more )?about|details?|what about|how about|why)\b", re.I)
_IT = re.compile(r"\b(?:it|that|this)(?: one)?\b", re.I)
_THEM = re.compile(r"\b(?:them|these|those|any of|which|each|all of|both|they)\b", re.I)
_THING = r"(?P<x>[\w&+./ -]{2,60}?)"
_KIND = r"(?:\s+(?:companies|company|startups?|roles?|jobs?|firms?|work|ones|places))"
_CHANGES: tuple[tuple[str, bool, re.Pattern[str]], ...] = (
    ("*", False, re.compile(rf"^(?:{_THING}{_KIND}? (?:is|are) (?:fine|ok|okay|allowed|good)(?: again| now)?|(?:allow|include|forget|stop (?:avoiding|requiring)) {_THING.replace('<x>', '<y>')}{_KIND}?(?: again)?)$", re.I)),
    ("dealbreakers", True, re.compile(rf"^(?:no(?: more)?|never|avoid|exclude|leave out|skip|rule out|i (?:do not|don't) (?:want|like)(?: to work (?:in|for|at|with))?|not interested in|nothing (?:in|with)) (?:any |anything (?:in|with) )?{_THING}{_KIND}?$", re.I)),
    ("must_haves", True, re.compile(rf"^(?:it )?(?:must|has to|needs? to) (?:have|offer|be|mention|sponsor) {_THING}{_KIND}?$|^only {_THING.replace('<x>', '<y>')}{_KIND}$", re.I)),
    ("likes", True, re.compile(rf"^(?:i(?:'d)? (?:prefer|like|love|would like|want more)|prefer|more|focus on|i'm (?:most )?interested in) (?:working (?:in|on|at) )?{_THING}{_KIND}?$", re.I)),
)
_NO_TERM = re.compile(r"^(?:(?:it|that|this|them|one|ones|these|those|more|roles?|jobs?|thanks?|thank you|problem|worries|need|idea|mind|way|details?|info\w*|(?:the )?(?:first|second|third|fourth|fifth|last|other|next)(?: one)?)$|(?:about|like|on|of|to|than|from) )", re.I)
_SAID = {"dealbreakers": "leave out everything about {x}", "must_haves": "leave out every posting that does not mention {x}", "likes": "put roles about {x} higher"}
_WHERE = "You can see it and undo it under What I've learned, on my page."


@dataclass(frozen=True)
class Change:
    list: str
    term: str
    add: bool

    @property
    def said(self) -> str:
        return _SAID[self.list].format(x=self.term) if self.add else f"stop holding {self.term} against a role or for it"


def change_in(text: str) -> Change | None:
    """The preference that a sentence states, by rule. None: it states none that can be read back in one line."""
    said = _LEADIN.sub("", " ".join(text.replace("’", "'").split())).strip(" .!")
    if "?" in said or len(said.split()) > 14:
        return None
    for name, add, rule in _CHANGES:
        if (m := rule.match(said)) is not None:
            term = p.clean(re.sub(r"^(?:the|a|an|any|more)\s+", "", next(x for x in m.groups() if x), flags=re.I))
            if name == "must_haves" and re.search(r"\bsponsor", said, re.I):
                term = "visa sponsorship"
            loose = re.match(r"no\s", said, re.I) and len(term.split()) > 2 and re.search(rf"{_KIND}$", said, re.I) is None        # "no I meant the other one"
            if len(term) > 1 and not loose and _NO_TERM.match(term) is None:
                return Change(name, term, add)
    return None


class ChatState(TypedDict, total=False):
    way: str
    told: Told


def which(text: str, items: list[dict], last: str | None) -> int | None:
    """The find that is meant: "the second one", a company's name, or "it" for the one that was spoken of last."""
    said = offline.terms(text) + re.findall(r"\b\d\b", text)
    if re.search(r"\blast one\b", text, re.I) and items:
        return len(items) - 1
    if (n := next((dialog._WHICH[w] for w in said if w in dialog._WHICH), None)) is not None and re.search(r"\b(?:the|number|no\.?|one)\b|^\W*\w+\W*$", text, re.I):
        return n if n < len(items) else None
    named = [i for i, x in enumerate(items) if set(offline.terms(text)) & set(offline.terms(str(x["fields"].get("company") or "")))]
    if len(named) == 1:
        return named[0]
    return next((i for i, x in enumerate(items) if x["key"] == last), None) if _IT.search(text) else None


def way_of(text: str, has: bool, one: int | None, r: Routine | None) -> str | None:
    """None: Ask answers it."""
    if talking.in_danger(text) or len(text) > 600:
        return None
    if _DRAFT.search(text):
        return OUTREACH if has else None
    if _LEARNED.search(text) or _BACK.search(text):
        return PREFERENCES
    if one is not None and (_MORE.search(text) or any(rule.search(text) for _, rule in _MARKS)):
        return RESULTS
    if change_in(text) is not None:
        return PREFERENCES
    if _REMEMBER.search(text):
        return PREFERENCES
    if _COMPANY.search(text):
        return None
    if r is not None and r.owner is not None and _LOOK.search(text) and (research.JOBS.search(text) or re.search(r"\b(?:again|now)\b", text, re.I)):
        return LOOK
    if _LATEST.search(text):
        return RESULTS
    return RESULTS if has and (one is not None or _THEM.search(text)) else None


async def begin(app, agent: Agent, question) -> Callable[[Callable[[str], None]], Awaitable[Told]] | None:
    """Decided before anything is written: what answers this message, or None when Ask does."""
    r = await desk.looked_after(app)
    run, items = (await desk.latest(app, r) or (None, [])) if r is not None else (None, [])
    if r is None and (trial := await desk.tried(app)) is not None:
        r, run, items = trial                   # it looks after nothing yet: what its last trial found is its own to speak of
    one = which(question.text, items, desk._last(app).get(question.thread or ""))
    way = PREFERENCES if question.act is not None else way_of(question.text, bool(items), one, r)
    if way is None:
        return None
    talk = Chat(app, agent, question, r, run, items, one, way)

    async def answer(say: Callable[[str], None]) -> Told:
        talk.say = say
        state = await graph_library.walk(talk.build(), {}, max_steps=6)
        if state["told"].about:
            desk.remember(app, question.thread or question.id, state["told"].about)
        return state["told"]
    return answer


class Chat:
    def __init__(self, app, agent: Agent, question, r: Routine | None, run: dict | None, items: list[dict], one: int | None, way: str) -> None:
        self.app, self.agent, self.q, self.r, self.run, self.items, self.one, self.way = app, agent, question, r, run, items, one, way
        self.say: Callable[[str], None] = lambda _words: None

    def build(self):
        g = graph_library.StateGraph(ChatState)
        steps = {RESULTS: self.results, PREFERENCES: self.preferences, LOOK: self.look, OUTREACH: self.outreach}
        g.add_node("route", self.route)
        for name, step in steps.items():
            g.add_node(name, step)
            g.add_edge(name, graph_library.END)
        g.add_edge(graph_library.START, "route")
        g.add_conditional_edges("route", lambda s: s["way"], list(steps))
        return g.compile()

    async def route(self, _state: ChatState) -> dict:
        return {"way": self.way}

    # ── what it found ────────────────────────────────────────────────────────

    async def results(self, _state: ChatState) -> dict:
        text = self.q.text
        if self.r is None:
            return {"told": Told("I look after no routine yet, so I have found nothing. Tell me what roles you are after, and Vox can set up a routine for it.")}
        if self.one is None and not self.items or _LATEST.search(text) and self.one is None:
            return {"told": await self._last()}
        if self.one is None:
            return {"told": await self._from_the_finds(text)}
        item = self.items[self.one]
        for signal, rule in _MARKS:
            if rule.search(text) and not _WHY.search(text):
                return {"told": await self._mark(item, signal)}
        return {"told": Told(await self._more(item), about=item["key"])}

    async def _last(self) -> Told:
        if self.r.owner is not None:
            return await desk.found_last(self.app, self.r, me="Vox")
        return Told(f"In my last trial, {desk.when(self.run['ended_at'], routines.now_of(self.app), self.r)}, I found {roundup.number(len(self.items))}. Vox still looks after this routine, so nothing of it was told.", self.items, self.run["summary"])

    async def _mark(self, item: dict, signal: str) -> Told:
        name = roundup.titled(item)
        if signal in (learning.SAVE, learning.SKIP) and self.r.owner is not None:
            await routines.mark(self.app, self.r.id, self.run["id"], item["key"], signal)
            await routines.tell(self.app, self.r.id)
        else:
            await learning.record(self.app, item["key"], signal)
        said = {learning.SAVE: f"Saved: {name}.", learning.SKIP: f"Skipped: {name}. You will not see it again.", learning.APPLIED: f"Noted that you applied: {name}. Good luck.",
                learning.MORE: f"Noted. I'll look for more like {name}."}[signal]
        return Told(said, about=item["key"])

    async def _more(self, item: dict) -> str:
        """One find with the words of its page behind each fact, and why it stands where it does. By code."""
        found, fields = await learning.find(self.app, item["key"]) or {}, item["fields"]
        lines = [f"**{roundup.titled(item)}**", fields.get("line", "")]
        lines += [f"- {name.capitalize()}: \"{said}\"" for name, said in (found.get("quotes") or {}).items()]
        if (had := found.get("features")) and "score" in found:
            best = [NAMES[k] for k, v in sorted(had.items(), key=lambda x: -x[1]) if v >= learning.HIGH][:3]
            lines.append(f"I gave it {found['score']:g} of 100" + (f", mostly for {', '.join(best)}." if best else ".") + (f" What decided it: {fields['reason']}." if fields.get("reason") else ""))
        lines.append(f"The posting: {web_site(item['url'])}, checked when I found it.")
        return "\n".join(x for x in lines if x)

    async def _from_the_finds(self, text: str) -> Told:
        """An open question about the finds. The model has their stored facts and nothing else; a figure that is not in them ends its answer."""
        notes = []
        for n, x in enumerate(self.items, 1):
            found = await learning.find(self.app, x["key"]) or {}
            notes.append(f"[{n}] {roundup.titled(x)}. " + " ".join(f"{k}: {v}." for k, v in x["fields"].items() if k not in ("line", "reason") and v) + " " + " ".join(f"\"{q}\"" for q in (found.get("quotes") or {}).values()))
        passages = "\n".join(notes)
        try:
            said = facts._said(await Models(self.app).ask("scout_answer", f"{prompts.get('scout_answer')}{TASK}{text}", passages=passages, timeout_s=ANSWER_S, most=220))
        except ModelFailed:
            said = ""
        if not said or any(f not in passages.replace(",", "") and int(float(f)) > len(self.items) for f in facts.figures(said)):
            last = await self._last()
            return Told(f"I can't say that for sure from what I kept. {last.answer}", last.items, last.summary)
        return Told(re.sub(r"\s*\[\d+\]", "", said))

    # ── what it looks for ────────────────────────────────────────────────────

    async def preferences(self, _state: ChatState) -> dict:
        profiles, act = p.Profiles.for_app(self.app), self.q.act
        if self.r is not None:
            await profiles.first(self.r.task, self.r.searches)
        now = await profiles.now()
        if act is not None:
            return {"told": Told(await self._confirmed(profiles, act))}
        if back := _BACK.search(self.q.text):
            version = int(back[1])
            if await profiles.version(version) is None:
                return {"told": Told(f"There is no version {version}.")}
            return {"told": self._asks(f"Go back to version {version} of what I look for?", {"back": version}, now)}
        if (change := change_in(self.q.text)) is None and _REMEMBER.search(self.q.text):
            return {"told": Told("I keep only what roles you want, in a few words, such as: no crypto companies, or: I prefer robotics. Tell anything else to Vox, who remembers it for all of your agents.")}
        if change is None:
            return {"told": Told(told_of(now))}
        return {"told": self._asks(f"From the next time on I would {change.said}. Shall I keep that?", {"list": change.list, "term": change.term, "add": change.add}, now)}

    @staticmethod
    def _asks(question: str, act: dict, now: p.Profile | None) -> Told:
        return Told("I keep this only when you say yes.", card=cards.make(question, [("Yes, keep that", {"kind": desk.PROFILE, **act, "base": now.version if now else 0}), ("No, leave it as it is", {"kind": "no"})]))

    async def _confirmed(self, profiles: p.Profiles, act: dict) -> str:
        """After the yes. The card's row says what is changed, and never the caller."""
        if "back" in act:
            made = await profiles.back_to(act["back"])
        else:
            change = Change(act["list"], act["term"], act["add"])
            made = await profiles.change(change.list, change.term, add=change.add, why=f"You said it: I {change.said}.")
        return "That did not work, because it was changed somewhere else a moment ago. Tell me again." if made is None else f"Kept, from the next time on. This is version {made.version} of what I look for. {_WHERE}"

    # ── work ─────────────────────────────────────────────────────────────────

    async def look(self, _state: ChatState) -> dict:
        kind = desk.wants(f"find {self.q.text}") or (desk.FIND, "")
        said = await desk.begin(self.app, self.r, kind[1])
        return {"told": Told(said.replace(f"I've passed that to {self.r.owner}.", "I'm looking now."))}

    async def outreach(self, _state: ChatState) -> dict:
        one = self.one if self.one is not None else 0 if len(self.items) == 1 else None
        if one is None:
            return {"told": Told("For which one? Say its number or its company, such as: draft an intro for the first one.")}
        item, found = self.items[one], await learning.find(self.app, self.items[one]["key"]) or {}
        posting = "\n".join([roundup.titled(item), *(f"{k}: {v}" for k, v in item["fields"].items() if k not in ("line", "reason")), *(f"\"{q}\"" for q in (found.get("quotes") or {}).values())])
        about = "\n".join(x for x in (*(x for x in research.sentences(self.r.task) if x not in research.impersonal(self.r.task)), self.r.about, await p.career_facts(self.app)) if x)
        text = await draft.write(Models(self.app), f"{self.q.text}\nIt is for this posting. Use only facts of the posting and of the person that stand here, at most 120 words:\n{posting}", "", about, self.say)
        return {"told": Told(text if text == draft.NOTHING else f"{text}\n\n{draft.END}", about=item["key"])}


def web_site(url: str) -> str:
    return re.sub(r"^https?://(?:www\.)?", "", url).split("/", 1)[0]


def told_of(now: p.Profile | None) -> str:
    """What it looks for and what it learned, in words. By code."""
    if now is None:
        return "Nothing yet. I learn from what you save and skip, and from what you tell me here, such as: no crypto companies."
    t = now.targets
    lines = [f"- Roles: {', '.join(t.get('roles', []))}" if t.get("roles") else "", f"- Field: {', '.join(t.get('fields', []))}" if t.get("fields") else "", f"- Places: {', '.join(t.get('places', []))}" if t.get("places") else "",
             f"- You like: {', '.join(t.get('likes', []))}" if t.get("likes") else "", f"- Must have: {', '.join(now.must_haves)}" if now.must_haves else "", f"- Left out: {', '.join(now.dealbreakers)}" if now.dealbreakers else "",
             *(f"- Counts {'more' if v > 1 else 'less'} than usual: {NAMES[k]}" for k, v in now.weights.items() if v != 1 and k in NAMES)]
    return "\n".join([f"This is what I look for now, version {now.version}. {now.why}", *(x for x in lines if x), _WHERE])
