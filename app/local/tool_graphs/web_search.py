"""The web search's graph (VOX-TLS-010). It runs on the delegate lane, which can cancel, change or keep it.

    understand ──> do ──> check ──> write ──> say
                    ^       │
                    └───────┘  nothing found: once more with the telling words alone

    understand   the words to look up, without "can you search for". Something that changes gets the month
                 and the year, or old pages win
    do           web.search
    check        nothing found, or no answer from the provider
    write        the reply model makes one or two sentences from the results, which it is given as data. A sentence
                 with a number that no result holds is left out: that is where a small model invents. When the
                 model is too busy to answer in 6 seconds, the first result is read out instead
    say          those sentences and which site they come from
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from urllib.parse import urlsplit

from app.local import cards
from app.local.tool_graphs.shape import CHECK, DO, END, SAY, UNDERSTAND, Graph, Talk
from app.local.tools import builtin, web_search
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext

WRITE = "write"
NOTHING = "I found nothing about that on the web."
NOT_CLEAR = "I found pages about that, but none that answers it clearly."
LATE = "I couldn't finish looking that up."
WRITE_S = 6.0                    # past it the first result is read out as it stands
NO_ANSWER = "NO ANSWER"          # what the writer says when the results do not answer; never spoken

_CHANGES = re.compile(r"\b(?:latest|current(?:ly)?|recent(?:ly)?|now|today|tonight|this (?:week|month|year|season)|last night|yesterday"
                      r"|news|price|score|who won|weather)\b", re.IGNORECASE)
QUOTE_CHARS = 260
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_FILLER = frozenset("a an the is are was were do does did can could would will of for to in on at and or me my i you please what whats"
                    " what's who whos who's when where which how why tell about find search look up it that this there has have".split())
_NUMBER = re.compile(r"\d[\d.,]*")
_SOURCE = re.compile(r"\((https?://[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)$")

Write = Callable[[str], Awaitable[list[str]]]       # the results, wrapped by the writer -> sentences


async def look_up(app, *, request: str, query: str, ctx: CallContext, write: Write, today: datetime) -> str:
    """The text to deliver: an answer with its source, or a line that says why there is none."""
    talk = await GRAPH.run(Talk(app, ctx, request, {"query": query, "today": today}, lent=write))
    return " ".join(talk.said)


async def understand(talk: Talk) -> str:
    query = " ".join(talk.args["query"].split())[:480]
    if _CHANGES.search(talk.words) and not _YEAR.search(query):
        query = f"{query} {talk.args['today']:%B %Y}"
    talk.args["query"] = query
    return DO


async def do(talk: Talk) -> str:
    talk.tries += 1
    talk.outcome = await tool_runtime.call(talk.app, builtin.WEB_SEARCH, {"query": talk.args["query"]}, talk.ctx, web_search.execute)
    return CHECK


async def check(talk: Talk) -> str:
    out = talk.outcome
    if not out.executed:
        return SAY
    if out.result["result_count"]:
        return WRITE
    fewer = " ".join(w for w in re.findall(r"[\w'’-]+", talk.args["query"]) if w.lower() not in _FILLER)
    if talk.tries < 2 and fewer and fewer != talk.args["query"]:
        talk.args["query"] = fewer
        return DO
    return SAY


async def write(talk: Talk) -> str:
    results = talk.outcome.result["text"]
    try:
        async with asyncio.timeout(WRITE_S):
            sentences = await talk.lent(results)
    except TimeoutError:                # the model is busy: what was found is still worth hearing
        talk.args["answer"], talk.args["quoted"] = _first(results), True
        return SAY
    known = {_figure(n) for n in _NUMBER.findall(f"{results} {talk.words} {talk.args['today']:%d %Y}")}
    if any(re.search(r"\bno answer\b", s, re.IGNORECASE) for s in sentences):
        sentences = []
    talk.args["answer"] = [s for s in sentences if all(_figure(n) in known for n in _NUMBER.findall(s))]
    return SAY


def _figure(number: str) -> str:
    """A number whatever its commas: 1,815 and 1815 are one, and so are 553.30 and 553.3."""
    plain = number.rstrip(".,").replace(",", "")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


async def say(talk: Talk) -> str:
    out = talk.outcome
    if not out.executed:
        talk.said = [out.line]
    elif not out.result["result_count"]:
        talk.said = [NOTHING]
        cards.show(web_search.card(()))
    elif not talk.args.get("answer"):
        talk.said = [NOT_CLEAR]
        cards.show(web_search.card(out.items, note=NOT_CLEAR), talk.app)
    else:
        cards.show(web_search.card(out.items, answer="" if talk.args.get("quoted") else " ".join(talk.args["answer"])), talk.app)
        site = None if talk.args.get("quoted") else _site(talk.args["answer"], out.result["text"])
        talk.said = [*talk.args["answer"], *([f"That's from {site}."] if site else [])]
    return END


def _first(results: str) -> list[str]:
    """The first result in its own words, said to be that."""
    line = results.splitlines()[0]
    found = _SOURCE.search(line)
    title, _, text = (line[:found.start()] if found else line).partition(". ")[2].partition(": ")
    text = text.strip() or title
    if len(text) > QUOTE_CHARS:
        cut = max(text.rfind(end, 0, QUOTE_CHARS) for end in (". ", "! ", "? "))
        text = text[:cut + 1] if cut > 40 else text[:QUOTE_CHARS].rsplit(" ", 1)[0] + "."
    site = _site([text], line)
    return [f"Here's the first result{f', from {site}' if site else ''}: {text}"]


def _site(answer: list[str], results: str) -> str | None:
    """The site of the result that shares the most telling words with the answer, by a name that can be said."""
    words = {w for w in re.findall(r"[\w.,]+", " ".join(answer).lower().rstrip(".")) if len(w) > 3 or w[0].isdigit()}
    best, chosen = 0, None
    for line in results.splitlines():
        if m := _SOURCE.search(line):
            shared = len(words & set(re.findall(r"[\w.,]+", line.lower())))
            if shared > best:
                best, chosen = shared, m.group(1)
    if chosen is None:
        return None
    parts = (urlsplit(chosen).hostname or "").removeprefix("www.").split(".")
    parts.pop()                                             # .com, .org, .uk
    if len(parts) > 1 and len(parts[-1]) <= 3:              # bbc.co.uk, gov.uk stays
        parts.pop()
    name = re.sub(r"[^A-Za-z0-9 ]", " ", parts[-1]).strip()
    return None if not name else name.upper() if len(name) <= 4 else name.capitalize()


GRAPH = Graph(route="web_search", tools=(builtin.WEB_SEARCH,), asks=lambda _app, _text: None, answers=lambda _text: False,
              late=LATE, within_s=25.0, more={CHECK: (WRITE,), WRITE: (SAY,)}, asks_back=False,
              steps={UNDERSTAND: understand, DO: do, CHECK: check, WRITE: write, SAY: say})
