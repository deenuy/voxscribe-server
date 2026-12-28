"""The graph of a connector the person added (VOX-TLS-027): "ask Garden Notes about ...", "search Garden Notes
for ...".

    understand   which connector, by the name the person gave it, and which of its tools can take the question: one
                 that only reads, that they ticked for the assistant, and that needs nothing but words
    do           the call (connectors/added.py)
    check        whether something came back
    write        the reply model makes one or two sentences of it, which it is given as data
    say          those, and which connector they come from

No model chooses the tool or its arguments. A connector whose tools need more than words is used from its page.
"""
from __future__ import annotations

import asyncio
import re

from app.local.cards import Progress
from app.local.connectors import added
from app.local.tool_graphs.shape import CHECK, DO, END, SAY, UNDERSTAND, Graph, Talk
from app.local.tools import builtin
from app.local.usage.features import doing

WRITE, WRITE_S = "write", 8.0
WRITE_CHARS = 4_000             # of what came back, for the reply model: more of it only takes longer
ASKING = "Asking {title}."
LATE = "That connector took too long."
NOTHING = "{title} found nothing about that."
ONLY_ON_ITS_PAGE = "I can't ask {title} that by voice. You can use it on its page under Tools."
BUSY = "{title} answered, but I couldn't put it in words in time. It's on its page under Tools."

_ASKED = re.compile(r"^\s*(?:(?:hey vox|vox|ok|okay|please|can you|could you)[\s,]+)*(?:ask|use|search|look in|check with|check)\s+(?P<rest>.+)$", re.IGNORECASE)
_LINK = r"\s*[,:]?\s+(?:(?:about|for|to (?:find|search(?: for)?|look up|tell me|explain)|to|on|what|how|who|when|where|why|which|whether|if)\b\s*)"
# What a tool may call its one question, in the order of preference, and what it may want beside it.
_QUESTION = ("query", "question", "search_phrase", "search_query", "q", "text", "prompt")
_FIXED = {"objective": "Answer the person's question.", "userQuery": None}


def may_be(text: str) -> bool:
    """Whether to look up the connectors at all: a turn that asks nobody costs no query."""
    return _ASKED.match(text) is not None


def match(text: str, connectors: list[added.Added]) -> dict | None:
    if (m := _ASKED.match(text)) is None:
        return None
    rest = m.group("rest").strip().rstrip("?.!")
    for connector in sorted(connectors, key=lambda c: -len(c.title)):
        found = re.match(rf"(?:the\s+)?{re.escape(connector.title)}(?={_LINK})(?P<words>.+)$", rest, re.IGNORECASE)
        if found is not None:
            words = re.sub(r"^\s*[,:]?\s*(?:about|for|to (?:find|search(?: for)?|look up|tell me|explain)|to|on|whether|if)\b\s*", "",
                           found.group("words"), flags=re.IGNORECASE).strip()
            return {"connector": connector, "words": words} if words else None
    return None


def fitting(tools: tuple[added.AddedTool, ...], words: str) -> tuple[str, dict] | None:
    """(the tool, its arguments) for the first tool that needs nothing but the words."""
    best = None
    for tool in tools:
        if not (tool.enabled and tool.reads_only):
            continue
        properties, needed = tool.schema.get("properties") or {}, set(tool.schema.get("required") or ())
        name = next((q for q in _QUESTION if (properties.get(q) or {}).get("type") == "string"), None)
        if name is None or needed - {name, *_FIXED}:
            continue
        arguments = {name: words, **{k: _FIXED[k] or words for k in needed if k in _FIXED}}
        rank = (_QUESTION.index(name), 0 if re.search(r"search|ask|query|find", tool.name, re.IGNORECASE) else 1, tool.name)
        if best is None or rank < best[0]:
            best = (rank, tool.name, arguments)
    return best[1:] if best is not None else None


async def understand(talk: Talk) -> str:
    connector = talk.args["connector"]
    found = fitting(connector.tools, talk.args["words"])
    if found is None:
        talk.said = [ONLY_ON_ITS_PAGE.format(title=connector.title)]
        return SAY
    talk.args["tool"], talk.args["arguments"] = found
    return DO


async def do(talk: Talk) -> str:
    talk.tries += 1
    talk.outcome = await added.call(talk.app, talk.args["connector"].id, talk.args["tool"], talk.args["arguments"], talk.ctx)
    return CHECK


async def check(talk: Talk) -> str:
    return WRITE if talk.outcome.executed and talk.outcome.result["result_count"] else SAY


async def write(talk: Talk) -> str:
    from app.local import reply_chain

    writer = reply_chain.results_writer(talk.app, talk.args["words"], source=builtin.ADDED_CALL)
    try:
        async with asyncio.timeout(WRITE_S):
            with doing("added_connector"):
                talk.args["answer"] = await writer(talk.outcome.result["text"][:WRITE_CHARS])
    except TimeoutError:
        talk.args["busy"] = True
    return SAY


async def say(talk: Talk) -> str:
    title, out = talk.args["connector"].title, talk.outcome
    if out is not None:
        answer = [s for s in talk.args.get("answer", ()) if not re.search(r"\bno answer\b", s, re.IGNORECASE)]
        talk.said = ([out.line] if not out.executed else [BUSY.format(title=title)] if talk.args.get("busy")
                     else [*answer, f"That's from {title}."] if answer else [NOTHING.format(title=title)])
    return END


GRAPH = Graph(route="added_connector", tools=(builtin.ADDED_CALL,), asks=lambda _app, _text: None, answers=lambda _text: False,
              late=LATE, within_s=20.0, more={CHECK: (WRITE,), WRITE: (SAY,)}, asks_back=False,
              first=lambda args: Progress(ASKING.format(title=args["connector"].title)),
              steps={UNDERSTAND: understand, DO: do, CHECK: check, WRITE: write, SAY: say})
