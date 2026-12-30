"""What the assistant remembers, in a conversation (VOX-RPL-006 items 9 to 12). Personal mode only.

Only what the person stated or confirmed takes part: trust `user_stated` or `owner_asserted`, active,
about the person or their household. What came from outside, what waits for the owner and what a role
concluded never does.

Two ways in, both asked by the turn router (app/local/turns/router.py):

  RecallDialog   questions about memory itself, answered by rule from the records, with no model:
                 "what do you remember about me", "what did I tell you about the dentist", "do you
                 remember my sister's name", "when is my pottery class". With nothing there the answer
                 says so. After one item was read out, "no, it's Tuesday now" makes a new version of it.
                 "What do we know about <project>?" is answered from that project's memory, by its name only
  for_reply      a few items for the reply model, for every other turn. Words find them at once.
                 Meaning helps only when the question's embedding is ready within EMBED_WAIT_S: a turn
                 never waits for an embedding model

Nothing here logs what is remembered or what was asked: counts and times only.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass

from app.local import about_me, assembled, cards, companion
from app.local.memory_store import profile, service, uses
from app.local.memory_store import records as r
from app.local.memory_store.scan import scan
from app.local.memory_store.store import MemoryStore
from app.local.observability import trace as traces
from app.local.tools import builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext, ToolFailed, ToolResult

log = logging.getLogger("app.local.memory.recall")

ROUTE = "recall"

# ── for the reply model ──────────────────────────────────────────────────────

# Far below the caps of a role in a run (records.py): each word here is read before the first sentence.
REPLY_ITEMS = 3
REPLY_CHARS = 400               # pinned blocks and items together
EMBED_WAIT_S = 0.06
TURN_WAIT_S = 0.15              # all of it, a slow database included: past it the reply goes without
SHARED_WAIT_S = 0.10            # the same with shared memory on (VOX-AGT-023 item 4)
# A turn that is only this looks for nothing (VOX-AGT-024 item 6).
_NOTHING_ASKED = re.compile(r"^\s*(?:(?:ok(?:ay)?|thanks?(?: you)?(?: (?:so|very) much| a lot)?|yes|yeah|yep|no|nope|sure|great|good|nice|cool|right|alright|fine|perfect"
                            r"|got it|i see|hi|hello|hey|bye|goodbye|good (?:morning|afternoon|evening|night)|please|vox)\b[\s,.!?]*)+$", re.IGNORECASE)
MIN_SIMILARITY = 0.62           # of nomic-embed-text; below it two sentences only share a language

# Words that say nothing about what a turn is about, as the database's stemmer writes them.
COMMON = frozenset({
    "abl", "actual", "also", "alway", "anoth", "anyth", "ask", "back", "best", "big", "call", "came", "come", "could",
    "day", "differ", "even", "ever", "everi", "find", "first", "get", "give", "go", "good", "got", "great", "happen",
    "help", "hey", "keep", "kind", "know", "last", "let", "like", "littl", "long", "look", "lot", "made", "make", "mani",
    "may", "mean", "much", "need", "never", "new", "next", "nice", "now", "ok", "okay", "old", "one", "peopl", "pleas",
    "put", "realli", "rememb", "right", "said", "say", "see", "show", "someth", "start", "still", "sure", "take", "talk",
    "tell", "thank", "thing", "think", "time", "today", "tomorrow", "tonight", "tri", "two", "us", "use", "vox", "want",
    "way", "week", "well", "whi", "work", "would", "year", "yes", "yesterday"})

_REPLY_BLOCK = ("In earlier conversations they told you, in their own words:\n{items}\n"
                "Go by this when it matters for what they say next. Otherwise leave it out.")


async def for_reply(app, text: str, turn_id: str | None = None) -> str | None:
    """What the reply model is given for this turn, or None. Never raises, and never holds the turn up
    for longer than TURN_WAIT_S. What it was given is noted on the turn, for its receipt (uses.py)."""
    if product_mode(app) != "personal":
        return None
    shared, embedded = profile.on(app), {}
    if shared and _NOTHING_ASKED.match(text):
        return None
    started = time.monotonic()
    try:
        async with asyncio.timeout(SHARED_WAIT_S if shared else TURN_WAIT_S):
            store = MemoryStore.for_app(app)
            if not await store.has_stated():
                return None
            question = asyncio.create_task(service.embedded_question(app, text))
            try:
                words = [w for w in await store.lexemes(text) if w not in COMMON]
                await asyncio.wait({question}, timeout=max(0.0, EMBED_WAIT_S - (time.monotonic() - started)))
                embedded = question.result() if question.done() else {}
            finally:
                question.cancel()
            items = await store.stated(words, **embedded, least=MIN_SIMILARITY, limit=REPLY_ITEMS)
    except Exception as exc:  # noqa: BLE001 - a reply without memory is still a reply
        log.warning("memory: nothing for the reply error=%s timed_out=%s ms=%d", type(exc).__name__, isinstance(exc, TimeoutError),
                    int((time.monotonic() - started) * 1000))
        return None
    said = now.ids() if shared and (now := profile.held(app)) is not None else frozenset()     # the profile says these already
    lines, given, left = [], [], REPLY_CHARS
    for item in (i for i in items if i.id not in said):
        line = " ".join(item.content.split())
        if len(line) <= left:
            lines.append(f'- "{line}"')
            given.append(item)
            left -= len(line)
    if given:
        uses.given(turn_id, given, text, COMMON)
        profile.used_soon(app, [i.id for i in given])
    took = int((time.monotonic() - started) * 1000)
    log.info("memory: for the reply items=%d by_meaning=%s ms=%d", len(lines), bool(embedded), took)
    if (trace := traces.current()) is not None:
        trace.add("memory", duration_ms=took, items=len(lines), of="reply")
    return _REPLY_BLOCK.format(items="\n".join(lines)) if lines else None


# ── questions about memory ───────────────────────────────────────────────────

SPOKEN_ITEMS = 4
MISSING = "I don't have that. Tell me to remember it, and I will."
NOTHING = "I don't have anything from before this conversation. Tell me to remember something, and I will."
CANNOT_LOOK = "I can't look at my memory right now."
WAITING = "You told me something about that, and it waits for your yes on the Memory screen."
ALL_WAITING = "What you told me waits for your yes on the Memory screen."
NOT_EXACTLY = "I don't have exactly that."
MORE = "There's more on the Memory screen."
SAY_IT_WHOLE = "Tell me the whole thing, and I'll change it. For example: remember that my class is on Friday."

_LEAD = r"^\s*(?:(?:hey vox|ok|okay|so|and|well|please)[\s,]+)*"
_END = r"\s*(?:again|please|then)?[\s?.!]*$"
_ABOUT_ME = re.compile(
    _LEAD + r"(?:what|which things|anything)(?: all)?(?: do| did| have| can)? (?:you|i) (?:still )?(?:remember|know|tell you|told you"
    r"|asked you to remember|ask you to remember)(?: (?:about|of) (?:me|myself))?" + _END, re.IGNORECASE)
# Said about anything, "what did I tell you about ..." asks this memory. "Do you remember ..." and "do you
# know ..." do when it is about the person ("my sister", "where I parked"); "do you remember the film" asks
# only when a record answers it.
_ASKED = re.compile(
    _LEAD + r"(?P<told>what (?:did|have) i (?:tell|told|say|said)(?: to)?(?: you)? about|what do you remember about"
    r"|do you (?:still )?(?:remember|know) what i (?:told|said)(?: to)?(?: you)? about)\s+(?P<topic>.+?)" + _END, re.IGNORECASE)
_KNOWN = re.compile(
    _LEAD + r"(?:do you (?:still )?(?P<how>remember|know)(?: (?:who|what|where|when|which))?|what do you (?P<how2>know) about)\s+"
    r"(?P<topic>.+?)" + _END, re.IGNORECASE)
_PROJECT = re.compile(_LEAD + r"what (?:do|did) (?:we|you|i) (?:still |already )?(?:know|remember|have|decide) (?:about|on|for|in) (?:the project )?(?P<name>.+?)" + _END,
                      re.IGNORECASE)
_OWN = re.compile(r"\b(?:my|our|i|we)\b", re.IGNORECASE)
_NO_TOPIC = frozenset({"me", "myself", "it", "that", "this", "them", "you"})
_MINE = re.compile(_LEAD + r"(?P<ask>what(?:'s| is| are| was)|who(?:'s| is| are)|when(?:'s| is| are| does| do)|where(?:'s| is| are| does| do| did)"
                   r"|which|how old is)\s+(?P<topic>.*\b(?:my|our|i|the)\b.*?)" + _END, re.IGNORECASE)
# A personal question that can only be answered from what the person said. Said by rule when nothing is
# there, because a reply model may make one up.
_KIN = (r"(?:sister|brother|mother|father|mum|mom|dad|son|daughter|wife|husband|partner|boyfriend|girlfriend|uncle|aunt|cousin"
        r"|nephew|niece|grandmother|grandfather|grandma|grandpa|friend|neighbou?r|boss|doctor|dentist|teacher|dog|cat|hamster"
        r"|horse|rabbit|bird|car|street|school|company)")
_TRAIT = r"(?:(?:full |first |last |middle )?name|birthday|age|address|(?:phone |mobile )?number|shoe size|job|favou?rite \w+)"
_PERSONAL = re.compile(rf"(?:my|our) (?:{_KIN}(?: \w+)?(?:'s|s)? )?{_TRAIT}", re.IGNORECASE)

_MY_NAME = re.compile(r"my (?:first )?name", re.IGNORECASE)

_WHEN = re.compile(r"\d|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day|\b(?:january|february|march|april|may|june|july|august|september|october"
                   r"|november|december|noon|midnight|morning|afternoon|evening|night|daily|weekly|every|one|two|three|four|five|six|seven"
                   r"|eight|nine|ten|eleven|twelve|spring|summer|autumn|winter|tomorrow|week|month|year)\b", re.IGNORECASE)
_WHERE = re.compile(r"\b(?:in|at|on|under|near|behind|by|beside|above|below|inside|outside|from|next|between|to)\b", re.IGNORECASE)
_QUESTION = re.compile(r"\?\s*$|^\s*(?:hey vox[\s,]+)?(?:what|who|when|where|which|how|do|does|did|can|could|is|are|will|would)\b",
                       re.IGNORECASE)

_SWAP = {"i": "you", "me": "you", "my": "your", "mine": "yours", "myself": "yourself", "our": "your", "ours": "yours", "we": "you",
         "us": "you", "am": "are", "i'm": "you're", "i've": "you've", "i'll": "you'll", "i'd": "you'd", "we're": "you're",
         "we've": "you've", "you": "I", "your": "my", "yours": "mine", "you're": "I'm"}
_WORD = re.compile(r"[A-Za-z']+")


# Words a remembered sentence can start with so that "You told me that" can go in front of it.
_STARTS = frozenset({*_SWAP, "the", "there", "a", "an", "it", "every", "each"})


def to_the_person(content: str) -> str:
    """The person's own words, said back to them: "My sister ..." becomes "your sister ..."."""
    text = _WORD.sub(lambda m: _SWAP.get(m.group(0).lower(), m.group(0)), content.replace("’", "'"))
    for wrong, right in (("you was", "you were"), ("I are", "I am"), ("I were", "I was")):
        text = re.sub(rf"\b{wrong}\b", right, text)
    return text.strip().rstrip(".!")


def spoken(item: r.Item) -> str:
    """One remembered thing as a sentence that is true of where it came from."""
    lead = "You told me" if item.source_kind in (r.SOURCE_TURN, r.OWNER) else "You confirmed"
    text = to_the_person(item.content)
    first = _WORD.match(item.content.replace("’", "'"))
    if first is None or first.group(0).lower() not in _STARTS:
        return f"{lead}: {text}."
    if not re.match(r"I\b", text):
        text = text[0].lower() + text[1:]
    return f"{lead} that {text}."


@dataclass(frozen=True)
class Asked:
    """A question about memory. `topic` None: everything. `sure`: it can be answered from memory only."""

    topic: str | None
    sure: bool
    kind: str = ""                  # when, where, or empty


def match(text: str) -> Asked | None:
    said = text.replace("’", "'").strip()
    if _ABOUT_ME.match(said):
        return Asked(None, True)
    if (m := _ASKED.match(said)) and m.group("topic").lower() not in _NO_TOPIC:
        return Asked(m.group("topic"), True)
    if (m := _KNOWN.match(said)) and m.group("topic").lower() not in _NO_TOPIC:
        own = _OWN.search(m.group("topic")) is not None
        if own or m.group("how"):
            return Asked(m.group("topic"), own) if own or m.group("how").lower() == "remember" else None
    if m := _MINE.match(said):
        topic = m.group("topic")
        return Asked(topic, _PERSONAL.fullmatch(topic) is not None, _WORD.match(m.group("ask")).group(0).removesuffix("'s").lower())
    return None


# ── "no, it's Tuesday now" ───────────────────────────────────────────────────

_NO = r"^\s*(?:no|nope|actually|wait|that's (?:wrong|not right|old|out of date)|not any ?more)\b[\s,.!]*"
_FIX = re.compile(rf"(?:{_NO}(?:actually[\s,]+)?|^\s*)(?P<what>(?:it's|it is|he's|she's|they're|he|she|they|it|my|our|i|i'm)\b.+?)"
                  r"(?P<now>\s+(?:now|these days|instead))?[\s.!]*$", re.IGNORECASE)
_SAYS_NO = re.compile(_NO + r"(?=\w)", re.IGNORECASE)
_WRONG = re.compile(r"^\s*(?:no[\s,.]+)?that's (?:wrong|not right|out of date|not true)(?: any ?more)?[\s.!]*$", re.IGNORECASE)
_VERB = r"(?:is|are|was|were|lives?|works?|has|have|had|likes?|prefers?|goes|starts?|ends?|opens?|closes?|needs?|drives?|plays?)"
_PARTS = re.compile(rf"^(?P<subject>.+?)\s+(?P<verb>{_VERB})\s+(?P<place>(?:on|at|in|called|named|for|from|as)\s+)?(?P<old>.+)$",
                    re.IGNORECASE)
_DAY = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b", re.IGNORECASE)


# "No, it's fine" corrects nothing.
_NO_VALUE = re.compile(r"(?:not|n't|fine|ok(?:ay)?|good|great|right|true|correct|all right|alright|nothing|cool|perfect|enough|all|me|you)\b",
                       re.IGNORECASE)
_PLACED = re.compile(r"(?P<place>on|at|in|under|near|behind|called|named|for|from)\s", re.IGNORECASE)


def corrected(content: str, said: str) -> str | None:
    """The remembered sentence with the person's correction in it, or None when the words are no
    correction, or do not say how the sentence should read. Without a "no" in front ("it's cold now")
    only a day or a place is taken for one."""
    said = said.replace("’", "'").strip()
    m = _FIX.match(said)
    if m is None or said.endswith("?"):
        return None
    denied = _SAYS_NO.match(said) is not None
    if not denied and not m.group("now"):
        return None
    what, parts = m.group("what").strip(), _PARTS.match(content.replace("’", "'").rstrip(" .!"))
    if re.match(r"(?:my|our|i|i'm)\b", what, re.IGNORECASE):
        shared = {w.lower() for w in _WORD.findall(what)} & {w.lower() for w in _WORD.findall(content)} - _SMALL
        return what[0].upper() + what[1:] if denied and shared and len(what.split()) > 2 else None
    if parts is None:
        return None
    subject, verb, place, old = (parts.group(k) or "" for k in ("subject", "verb", "place", "old"))
    if value := re.match(r"(?P<who>it's|it is|he's|she's|they're)\s+(?P<new>.+)", what, re.IGNORECASE):
        new = value.group("new")
        day = re.sub(r"^on\s+", "", new, flags=re.IGNORECASE)
        if _DAY.fullmatch(day) and _DAY.search(old):
            return f"{subject} {verb} {place}{_DAY.sub(day, old, count=1)}"
        if _NO_VALUE.match(new) or not (denied or _PLACED.match(new)):
            return None
        if not value.group("who").lower().startswith("it") and verb.lower() not in ("is", "are", "was", "were"):
            return None                             # "she's wonderful" is no city
        return f"{subject} {verb} {'' if _PLACED.match(new) else place}{new}"
    if denied and (rest := re.match(rf"(?:he|she|they|it)\s+(?P<rest>{_VERB}\b.+)", what, re.IGNORECASE)):
        return f"{subject} {rest.group('rest')}"
    return None


# ── the dialog ───────────────────────────────────────────────────────────────


class RecallDialog:
    """One per device or client session. `_last` is the one item that was read out in the turn before."""

    def __init__(self, app) -> None:
        self._app = app
        self._last: dict[str, r.Item] = {}

    def forget(self) -> None:
        self._last.clear()

    def session_closed(self, session_id: str) -> None:
        self._last.pop(session_id, None)

    async def handle(self, text: str, *, session_id: str, turn_id: str | None, history: Sequence[dict] | None,
                     facts: str | None) -> list[str] | None:
        """The sentences that answer, or None when this is not a question for memory. `facts` is what
        this conversation's own notes hold (app/local/voice/memory.py). Never raises: a memory that
        does not answer costs an everyday question nothing, and a question about memory is told so."""
        last = self._last.pop(session_id, None)
        if product_mode(self._app) != "personal":
            return None
        try:
            if about_me.on(self._app) and (kind := about_me.kind_of(text)) is not None and (kind != about_me.TRAIT or (named := match(text)) is None or not await self._find(named)):
                before = "\n".join(m["content"] for m in (history or ())[-4:] if m.get("role") == "assistant")
                said = await about_me.answer(self._app, text, kind, aloud=True, before=before)
                companion.passed(said)
                return [said]
            return await self._answer(text, last, session_id, turn_id, history, facts)
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the person still gets an answer
            log.warning("memory: a question was not looked up error=%s", type(exc).__name__)
            asked = match(text)
            return [CANNOT_LOOK] if asked is not None and asked.sure else None

    async def _answer(self, text: str, last: r.Item | None, session_id: str, turn_id: str | None,
                      history: Sequence[dict] | None, facts: str | None) -> list[str] | None:
        ctx = CallContext(session_id=session_id, turn_id=turn_id)
        if last is not None and (new := corrected(last.content, text)) is not None:
            return await self._correct(last, new, ctx, session_id)
        if last is not None and _WRONG.match(text.replace("’", "'")):
            self._last[session_id] = last
            return [SAY_IT_WHOLE]
        asked = match(text)
        if (asked is None or asked.topic is not None) and (named := await self._project(text, ctx)) is not None:
            return named
        if asked is None:
            return None
        if asked.topic is not None and _MY_NAME.fullmatch(asked.topic) and assembled.on(self._app) and (name := (await assembled.parts(self._app)).get("name")):
            return [f"You're {name}."]              # what Vox calls them, whether or not they ever said "remember"
        found: list[r.Item] = []

        async def look(args: dict) -> ToolResult:
            found.extend(await self._find(asked))
            return ToolResult(fields={"count": len(found)}, items=tuple(found))

        if not asked.sure:
            # An everyday question: a rule answers only when a record does, and leaves no trace otherwise.
            async with asyncio.timeout(TURN_WAIT_S):
                found = await self._find(asked)
                if not found:
                    return [WAITING] if await self._waits(asked.topic) else None
        outcome = await tool_runtime.call(self._app, builtin.MEMORY_RECALL, {"about": (asked.topic or "everything")[:200]}, ctx,
                                          look if asked.sure else _given(found))
        if not outcome.executed:
            return [outcome.line]
        if found:
            cards.show(cards.Checklist(timeZone="UTC", toDo=False, more=len(found) > SPOKEN_ITEMS, items=[
                cards.ChecklistItem(title=i.content, due=None, overdue=False, list=None) for i in found[:SPOKEN_ITEMS]]), self._app)
            if len(found) == 1:
                self._last[session_id] = found[0]
            uses.read_out(turn_id, found[:SPOKEN_ITEMS])
            lines = [*await _of_the_profile(self._app, asked), *(spoken(i) for i in found[:SPOKEN_ITEMS])]
            return [*lines, MORE] if len(found) > SPOKEN_ITEMS else lines
        if profile := await _of_the_profile(self._app, asked):
            return profile                      # nothing was saved, and the profile still says who they are
        if await self._waits(asked.topic):
            return [WAITING if asked.topic else ALL_WAITING]
        if asked.topic is None:
            return [NOTHING]
        if _said_here(asked.topic, history, facts):
            return None                         # this conversation holds it, and the reply model has that
        near = await self._near(asked.topic)
        uses.read_out(turn_id, [near] if near is not None else [])
        return [NOT_EXACTLY, spoken(near)] if near is not None else [MISSING]

    async def _project(self, text: str, ctx: CallContext) -> list[str] | None:
        """"What do we know about <project>?", when a project has exactly that name: the newest things it remembers.
        Asked in any other way, what a project remembers stays in the project."""
        from app.local.memory_store.projects import (
            ProjectMemory,  # lazy: it reads this module's words
        )

        m = _PROJECT.match(text.replace("\u2019", "'").strip())
        memory = ProjectMemory.for_app(self._app)
        if m is None or (project := await memory.named(m.group("name"))) is None:
            return None
        found: list[r.Item] = []

        async def look(_args: dict) -> ToolResult:
            for kind in (r.DECISION, r.FACT, r.PREFERENCE, r.QUESTION):
                found.extend(await memory.newest(project[0], kind, SPOKEN_ITEMS + 1))
            return ToolResult(fields={"count": len(found)}, items=tuple(found))
        outcome = await tool_runtime.call(self._app, builtin.MEMORY_RECALL, {"about": "a project"}, ctx, look)
        if not outcome.executed:
            return [outcome.line]
        lines = [_of_project(i) for i in found[:SPOKEN_ITEMS]]
        if not lines:
            return [f"I don't remember anything about {project[1]} yet."]
        return [*lines, f"There's more on the page of {project[1]}."] if len(found) > SPOKEN_ITEMS else lines

    async def _find(self, asked: Asked) -> list[r.Item]:
        store = MemoryStore.for_app(self._app)
        if asked.topic is None:
            return await store.stated([], limit=SPOKEN_ITEMS + 1, everything=True)
        words = await store.lexemes(_topic(asked.topic))
        if not words:
            return []
        items = await store.stated(words, all_words=True, limit=SPOKEN_ITEMS)
        items = [i for i in items if _same_one(asked.topic, i.content)]
        if asked.kind == "when":
            items = [i for i in items if _WHEN.search(i.content)]
        if asked.kind == "where":
            items = [i for i in items if _WHERE.search(i.content)]
        return items[:1] if not asked.sure else items

    async def _waits(self, topic: str | None) -> bool:
        """Whether something the person said about this is held back until they confirm it."""
        store = MemoryStore.for_app(self._app)
        words = await store.lexemes(_topic(topic)) if topic is not None else []
        return (topic is None or bool(words)) and await store.waits_for_the_owner(words)

    async def _near(self, topic: str) -> r.Item | None:
        """Something about the same person or thing, when the detail asked for is not there."""
        m = re.search(r"\b(?:my|our) (?P<who>\w+(?: \w+)?)'s\b", topic, re.IGNORECASE)
        if m is None:
            return None
        store = MemoryStore.for_app(self._app)
        items = await store.stated(await store.lexemes(m.group("who")), all_words=True, limit=1)
        return items[0] if items and _same_one(m.group(0), items[0].content) else None

    async def _correct(self, item: r.Item, content: str, ctx: CallContext, session_id: str) -> list[str]:
        made: list[r.Item] = []

        async def change(args: dict) -> ToolResult:
            if scan(args["what"]) is not None:
                raise ToolFailed("needs_the_screen")
            try:
                new = await MemoryStore.for_app(self._app).correct(args["item_id"], args["what"])
            except r.MemoryRefused as exc:
                raise ToolFailed(exc.code) from None
            if new is None:
                raise ToolFailed("gone")
            service.embed_soon(self._app)
            made.append(new)
            return ToolResult(fields={}, ref=new.id)

        outcome = await tool_runtime.call(self._app, builtin.MEMORY_CORRECT, {"item_id": item.id, "what": content}, ctx, change)
        if not outcome.executed or not made:
            return [outcome.line]
        self._last[session_id] = made[0]
        uses.kept(ctx.turn_id, made[0].id)
        return [outcome.line, spoken(made[0])]


async def _of_the_profile(app, asked: Asked) -> list[str]:
    """For "what do you know about me?": what the profile and Personalize hold, which is what an answer in writing goes by too
    (app/local/assembled.py). Empty for a question about one thing, and with VOXSCRIBE_ONE_VOX off."""
    if asked.topic is not None or not assembled.on(app):
        return []
    return (await assembled.assemble(app, assembled.VOICE)).known()


def _of_project(item: r.Item) -> str:
    if item.kind == r.QUESTION:
        return f"Still open: {item.content.rstrip('.?!')}."
    if item.trust == r.AGENT_INFERRED:
        return f"From one of your sessions, and not confirmed: {item.content.rstrip('.!')}."
    return spoken(item)


def _given(found: list[r.Item]):
    async def execute(_args: dict) -> ToolResult:
        return ToolResult(fields={"count": len(found)}, items=tuple(found))
    return execute


def _topic(topic: str) -> str:
    return re.sub(r"^(?:does|do|did|is|are|was)\s+", "", topic, flags=re.IGNORECASE)


def _same_one(topic: str, content: str) -> bool:
    """"My name" is not "my sister's name": what follows "my" has to follow it in the record too."""
    m = re.search(r"\b(?:my|our) (?P<first>\w+)", topic, re.IGNORECASE)
    return m is None or re.search(rf"\b(?:my|our) {re.escape(m.group('first'))}", content, re.IGNORECASE) is not None


_SMALL = frozenset("my our the a an is are was were do does did of in on at to for and or i you me it s about that".split())


def _said_here(topic: str, history: Sequence[dict] | None, facts: str | None) -> bool:
    """Whether the person said something about this in the conversation itself."""
    words = [w.lower().removesuffix("'s") for w in _WORD.findall(topic)]
    words = [w[:5] for w in words if w and w not in _SMALL]
    said = [m["content"] for m in history or () if m.get("role") == "user" and not _QUESTION.search(m["content"])]
    for text in (*said, *(facts or "").splitlines()):
        there = [w.lower() for w in re.findall(r"[A-Za-z]+", text)]
        if words and all(any(t.startswith(w) for t in there) for w in words):
            return True
    return False
