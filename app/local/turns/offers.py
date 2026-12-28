"""When no rule hears a request, the assistant offers the tool it seems to be for (VOX-TLS-030).

The rules come first: they are exact and take a millisecond. But nobody can write down every way to ask. So before the
reply model answers a turn that no rule took, its words are compared by meaning with ways to ask for each tool, and
the reply model picks one of the nearest or none. Only when both say the same is something offered:

    "am I clear on Friday afternoon"  ->  "Do you want me to look at your calendar for Friday afternoon?"
    "yes"                             ->  the turn goes on as "what's on my calendar Friday afternoon", which the rules know

No model starts a tool. The person's yes does, and what then runs has passed every rule: the days, the read-back, the
permission, the gate. A model may choose by itself only after the evaluation gate has a pass (VOX-OBS-007); the measurement is
`python -m evals.tool_choice`. Late, unsure or down, nothing is offered and the reply model answers as it always did.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from app.local.observability import trace as traces
from app.local.tools import builtin as b
from app.local.tools import runtime as tool_runtime
from app.local.tools.network import product_mode
from app.local.turns.offer_examples import EXAMPLES, TALK
from app.local.usage import meter
from app.local.usage.features import doing
from app.local.voice import spoken_time as st

log = logging.getLogger("app.local.turns.offers")

ROUTE = "offer"
LEAVE_IT = "Okay."
WITHIN_S = 1.5                  # comparing and picking together; the reply waits no longer
EXAMPLES_WITHIN_S = 30.0        # once, in the background
WINDOW_S = 30.0                 # how long a yes counts
MAX_WORDS = 40

_NEAREST, _SHORT_LIST = 4, 3
_QUERY = "search_query: "       # what the engine's embedding model expects before a short question


@dataclass(frozen=True)
class Offer:
    tool: str                       # its record: nothing is offered that this session may not use
    does: str                       # for the model
    ask: str                        # for the person; {when}, {what}, {place} are the person's own words
    say: str                        # for the rules
    needs: tuple[str, ...] = ()


OFFERS: Mapping[str, Offer] = {
    "calendar_read": Offer(b.APPLE_EVENTS, "see their appointments, or whether they are free or busy",
                           "Do you want me to look at your calendar{for_when}?", "what's on my calendar {when}"),
    "calendar_add": Offer(b.APPLE_CREATE_EVENT, "put an appointment in their calendar",
                          "Do you want me to put {what} in your calendar?", "add {what} to my calendar {when}", ("what", "when")),
    "reminder_set": Offer(b.REMINDER_CREATE, "be reminded of something at a time",
                          "Do you want a reminder to {what}?", "remind me {when} to {what}", ("what", "when")),
    "reminder_list": Offer(b.REMINDER_LIST, "hear which reminders are set", "Do you want to hear your reminders?", "what reminders do I have"),
    "timer_set": Offer(b.TIMER_START, "count down a length of time", "Do you want a timer for {when}?", "set a timer for {when}", ("when",)),
    "weather": Offer(b.WEATHER, "the weather somewhere, or what to wear or take because of it",
                     "Do you want me to look up the weather{in_place}{for_when}?", "what's the weather {in_place} {when}"),
    "things_list": Offer(b.THINGS_LIST, "see their tasks or to-dos", "Do you want me to look at your to-dos{for_when}?", "what's in Things {when}"),
    "things_add": Offer(b.THINGS_ADD, "add a task to their to-do list", "Do you want me to put {what} on your to-do list?",
                        "add {what} to Things {when}", ("what",)),
    "things_costs": Offer(b.THINGS_LIST, "what their subscriptions cost together", "Do you want me to add up your subscriptions?",
                          "how much do my subscriptions cost"),
    "memory_recall": Offer(b.MEMORY_RECALL, "something they told the assistant before", "Do you want me to look for what you told me about {what}?",
                           "what did I tell you about {what}", ("what",)),
    "promises": Offer(b.COMMITMENT_LIST, "what they promised or owe to others", "Do you want to hear what you promised?", "what did I promise"),
    "waiting": Offer(b.COMMITMENT_LIST, "what others still owe them", "Do you want to hear what you are waiting for?", "what am I waiting for"),
    "brief": Offer(b.BRIEF_READ, "an overview of their day", "Do you want your brief for today?", "what's my brief"),
    "web_search": Offer(b.WEB_SEARCH, "current facts, news, prices, opening hours", "Do you want me to look that up on the web?",
                        "search the web for {words}"),
}


@dataclass(frozen=True)
class Made:
    kind: str
    question: str
    words: str                      # what the turn goes on as after a yes


# (the instructions, the sentence, the shape) -> the model's answer; (sentences) -> their vectors
Pick = Callable[[str, str, Mapping[str, Any]], Awaitable[str]]
Embed = Callable[[list[str]], Awaitable[list[list[float]] | None]]


def _unit(vector: Sequence[float]) -> list[float]:
    size = sum(x * x for x in vector) ** 0.5 or 1.0
    return [x / size for x in vector]


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _said(part: Any, text: str) -> str:
    """The part, when the person said it word for word; else nothing."""
    if not isinstance(part, str):
        return ""
    wanted, heard = _tokens(part), _tokens(text)
    if not wanted or not any(heard[i:i + len(wanted)] == wanted for i in range(len(heard) - len(wanted) + 1)):
        return ""
    return " ".join(part.split()).strip(" ,.?!")


def _yours(words: str) -> str:
    """The person's words as the assistant says them: "call my bank" -> "call your bank"."""
    return re.sub(r"\b(my|me|I'm|I)\b", lambda m: {"my": "your", "me": "you", "I'm": "you're", "I": "you"}[m.group()], words)


def made(kind: str, picked: Mapping[str, Any], text: str) -> Made | None:
    offer = OFFERS[kind]
    parts = {name: _said(picked.get(name), text) for name in ("when", "what", "place")}
    if any(not parts[name] for name in offer.needs):
        return None
    if len(_tokens(parts["what"])) > len(_tokens(text)) - 2:    # the whole sentence is no detail of it
        if "what" in offer.needs:
            return None
    when = re.sub(r"^(?:for|on|in|at|by)\s+", "", parts["when"], flags=re.I)
    if kind == "timer_set":
        parts["when"] = when
    place = re.sub(r"^in\s+", "", parts["place"], flags=re.I)
    parts |= {"for_when": f" for {when}" if when else "", "in_place": f" in {place}" if place else "", "words": text.strip(" .?!")}
    words = " ".join(offer.say.format(**parts).split())
    asked = offer.ask.format(**{name: _yours(part) for name, part in parts.items()})
    return Made(kind, asked, words)


class Chooser:
    """Which tool a sentence is for. Holds the examples' vectors; asks nothing else of the engine."""

    def __init__(self, embed: Embed, pick: Pick) -> None:
        self._embed, self._pick = embed, pick
        self._known: list[tuple[str, str, list[float]]] = []

    @property
    def ready(self) -> bool:
        return bool(self._known)

    async def learn(self) -> bool:
        rows = [(kind, said) for kind, examples in EXAMPLES.items() for said in examples]
        vectors = await self._embed([_QUERY + said for _, said in rows])
        if vectors is not None:
            self._known = [(kind, said, _unit(v)) for (kind, said), v in zip(rows, vectors, strict=True)]
        return self.ready

    async def nearest(self, text: str) -> tuple[str, list[tuple[str, str]]]:
        """(what it is closest to, the short list with the nearest example of each)"""
        vectors = await self._embed([_QUERY + text])
        if not vectors:
            return TALK, []
        mine = _unit(vectors[0])
        top = sorted(((sum(x * y for x, y in zip(mine, v, strict=True)), kind, said) for kind, said, v in self._known), reverse=True)[:8]
        score: dict[str, float] = {}
        for near, kind, _ in top[:_NEAREST]:
            score[kind] = score.get(kind, 0.0) + max(0.0, near) ** 8
        first = {}
        for _, kind, said in top:
            first.setdefault(kind, said)
        return max(score, key=score.__getitem__), [(k, s) for k, s in first.items() if k != TALK][:_SHORT_LIST]

    async def choose(self, text: str) -> Made | None:
        kind, short = await self.nearest(text)
        if kind == TALK or kind not in dict(short):
            return None
        kinds = [k for k, _ in short]
        system = ("Does the person ask their assistant to do one of these now, for themselves?\n"
                  + "\n".join(f'- {k}: {OFFERS[k].does}. For example: "{said}"' for k, said in short)
                  + f"\n- {TALK}: talk, an opinion, a story, general knowledge or how something works\n"
                  "Give the tool. For when, what and place copy the person's exact words, or leave them empty.\n"
                  '"get milk on the list for Monday" has when "Monday" and what "get milk".')
        shape = {"type": "object", "required": ["tool", "when", "what", "place"], "properties": {
            "tool": {"type": "string", "enum": [*kinds, TALK]}, **{p: {"type": "string"} for p in ("when", "what", "place")}}}
        try:
            picked = json.loads(await self._pick(system, text, shape))
        except (ValueError, RecursionError):
            return None
        return made(kind, picked, text) if isinstance(picked, dict) and picked.get("tool") == kind else None


class OfferDesk:
    """The offers of the sessions: made, waiting for a yes, and gone."""

    def __init__(self, app) -> None:
        self._app = app
        self._chooser = Chooser(self._embed, self._pick)
        self._learning: asyncio.Task | None = None
        self._waiting: dict[str, tuple[Made, float]] = {}

    def has_pending(self, session_id: str) -> bool:
        made_, at = self._waiting.get(session_id, (None, 0.0))
        return made_ is not None and time.monotonic() - at <= WINDOW_S

    def session_closed(self, session_id: str) -> None:
        self._waiting.pop(session_id, None)

    def answered(self, text: str, session_id: str) -> tuple[str, bool]:
        """(the words the turn goes on with, whether it was a plain no). An offer is gone after one turn."""
        pending = self.has_pending(session_id)
        offer = self._waiting.pop(session_id, (None, 0.0))[0]
        if not pending or offer is None:
            return text, False
        reply, more = st.classify_reply(text)
        log.info("offer: kind=%s answer=%s", offer.kind, reply.name.lower())
        if reply is st.ReplyKind.YES:
            return offer.words, False
        return text, reply is st.ReplyKind.NO and not more

    async def make(self, text: str, session_id: str) -> str | None:
        """The question to ask instead of an answer, or None. Never raises, and takes at most WITHIN_S."""
        if product_mode(self._app) != "personal" or not 2 <= len(text.split()) <= MAX_WORDS or not self._ready():
            return None
        started = time.monotonic()
        try:
            async with asyncio.timeout(WITHIN_S):
                offer = await self._chooser.choose(text)
                if offer is not None and OFFERS[offer.kind].tool not in {t.name for t in await tool_runtime.offered(self._app)}:
                    offer = None
        except Exception as exc:  # noqa: BLE001 - the turn goes on without an offer
            log.warning("offer: none error=%s", type(exc).__name__)
            return None
        took = int((time.monotonic() - started) * 1000)
        if (trace := traces.current()) is not None:
            trace.add("offer", duration_ms=took, of=offer.kind if offer else TALK)
        log.info("offer: kind=%s ms=%d", offer.kind if offer else TALK, took)
        if offer is None:
            return None
        self._waiting[session_id] = (offer, time.monotonic())
        return offer.question

    def _ready(self) -> bool:
        """Whether the examples are known. The first turns after a start go without; nothing waits for them."""
        if not self._chooser.ready and (self._learning is None or self._learning.done()):
            self._learning = asyncio.create_task(self._learn())
        return self._chooser.ready

    async def _learn(self) -> None:
        try:
            async with asyncio.timeout(EXAMPLES_WITHIN_S):
                await self._chooser.learn()
        except Exception as exc:  # noqa: BLE001 - tried again at a later turn
            log.warning("offer: the examples are not ready error=%s", type(exc).__name__)

    async def _embed(self, texts: list[str]) -> list[list[float]] | None:
        with doing("tool_choice"):
            return await asyncio.to_thread(self._app.state.providers["embedding_provider"].embed, texts)

    async def _pick(self, system: str, text: str, shape: Mapping[str, Any]) -> str:
        settings = self._app.state.settings
        return await pick(settings.ollama_host, settings.voice_reply_model, system, text, shape, keep_alive=settings.llm_keep_alive)


async def pick(host: str, model: str, system: str, text: str, shape: Mapping[str, Any], *, keep_alive: str = "10m", timeout_s: float = WITHIN_S,
               transport: httpx.AsyncBaseTransport | None = None) -> str:
    """The reply model's pick. It is asked with the settings it is loaded with, or its server would load it again."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    body = {"model": model, "messages": messages, "stream": False, "format": shape, "keep_alive": keep_alive,
            "options": {"temperature": 0, "num_predict": 80}}
    address = host if "://" in host else f"http://{host}"
    with meter.Call(provider="ollama", model=model, own_machine=meter.on_own_machine(address, model), feature="tool_choice",
                    timeout_s=timeout_s, chars_in=len(system) + len(text)) as call:
        await call.permit()
        async with httpx.AsyncClient(timeout=timeout_s, transport=transport, trust_env=False) as client:
            res = await client.post(f"{address.rstrip('/')}/api/chat", json=body)
        res.raise_for_status()
        data = res.json()
        call.counted(data.get("prompt_eval_count"), data.get("eval_count"))
        return data["message"]["content"]
