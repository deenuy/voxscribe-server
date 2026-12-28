"""What fixed rules decide about a request before any model reads it (VOX-AGT-005, VOX-AGT-011).

    plan(request, search=)      the tool calls a rule chose: a sum in one or more steps, a search of
                                the person's library, or (search=True) a web search. None: no rule did
    permitted(request, specs)   the tools this run may use at all, best match first, from the words of
                                the request alone

`permitted` is what keeps text that a run reads from choosing a tool: it is worked out from the
person's request and never again, so a page, a mail or a book that asks for a change, or for a tool
the person's own words did not call for, gets nothing. A change also needs its own word in the
request: "archive the newsletters" permits the archive tool and not the trash.

Pure: no model, no I/O and no log of what was asked.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.local.tools import builtin, calc
from app.local.tools.spec import ToolSpec
from app.local.voice.delegate_lane import delegation_signal, request_topic

SUM, LIBRARY, WEB = "sum", "library", "web"


@dataclass(frozen=True)
class Call:
    tool: str
    args: dict
    say: str = ""               # the scripted line of its result; empty uses the record's own


@dataclass(frozen=True)
class Plan:
    kind: str
    agent: str
    calls: tuple[Call, ...]


# ── sums ─────────────────────────────────────────────────────────────────────

_THEN = re.compile(r"\s*(?:,|;|\band\b|\bthen\b)[\s,]*(?:(?:and|then)\b\s*)*(?=(?:split|divide|share|multiply|times"
                   r"|double|triple|halve|add|subtract|take)\b)")
_N = r"(\d+(?:\.\d+)?)"
_IT = r"(?:it|that|this|the (?:result|answer|total))"
# (what is asked of the result so far, the sum it makes, what is said)
_FOLLOW = tuple((re.compile(p), form, say) for p, form, say in (
    (rf"(?:split|divide|share) {_IT} (?:into )?{_N}(?: (?:equal )?(?:ways|parts|shares))?", "/ {n}",
     "Split {n} ways, that's {answer}."),
    (rf"(?:split|divide|share) {_IT} (?:between|among|amongst|by) {_N}(?: (?:people|of us|friends))?", "/ {n}",
     "Split {n} ways, that's {answer}."),
    (rf"(?:multiply|times) {_IT} by {_N}", "* {n}", "Times {n}, that's {answer}."),
    (rf"add {_N}(?: to {_IT})?", "+ {n}", "With {n} added, that's {answer}."),
    (rf"(?:subtract|take) {_N}(?: (?:from|off) {_IT})?", "- {n}", "With {n} taken off, that's {answer}."),
    (rf"double {_IT}", "* 2", "Doubled, that's {answer}."),
    (rf"triple {_IT}", "* 3", "Tripled, that's {answer}."),
    (rf"halve {_IT}", "/ 2", "Halved, that's {answer}."),
))


def _sum(request: str) -> Plan | None:
    said = " ".join(request.lower().split()).rstrip(" .?!")
    first, *rest = _THEN.split(said)
    expression = calc.match(first)
    if expression is None:
        return None
    calls = [Call(builtin.CALC, {"expression": expression})]
    for part in rest:
        words = re.sub(r",? please$", "", calc.digits_for_words(part.strip()).strip())
        found = next(((m, form, say) for shape, form, say in _FOLLOW if (m := shape.fullmatch(words))), None)
        if found is None:
            return None
        match, form, say = found
        n = match.group(1) if match.re.groups else ""
        # The sum so far goes in whole, not its rounded result, so nothing is lost between steps.
        expression = f"({expression}) {form.format(n=n)}"
        calls.append(Call(builtin.CALC, {"expression": expression}, say.replace("{n}", n)))
    if len(expression) > calc.MAX_CHARS:
        return None
    return Plan(SUM, "researcher", tuple(calls))


# ── the person's library ─────────────────────────────────────────────────────

_MY = r"\b(?:in|from|on|through|of)\s+(?:my|our|the)\s+(?:own\s+)?(?:book\s*|e-?book\s*)?(?:library|books|shelf|shelves|bookshelf)\b"
_ABOUT = r"(?:about|on|by|called|titled|regarding|covering|for)"
_LIBRARY = tuple((re.compile(p, re.IGNORECASE), tool) for p, tool in (
    (r"\bwhat\s+(?:do|does|did)\s+(?:my|our)\s+(?:books?|library)\s+say\s+(?:about|on)\s+(?P<topic>.+)", builtin.BOOKS_PASSAGES),
    (rf"\b(?:passages?|quotes?|pages?)\s+{_ABOUT}\s+(?P<topic>.+?)\s*{_MY}", builtin.BOOKS_PASSAGES),
    (rf"\b(?:books?|papers?|reports?|articles?|anything|something)\s+{_ABOUT}\s+(?P<topic>.+?)\s*{_MY}", builtin.BOOKS_FIND),
    (r"\b(?:search|look|check|go)\s+(?:in\s+|through\s+)?(?:my|our)\s+(?:book\s*)?(?:library|books|shelf|shelves)\s+(?:for|about)\s+"
     rf"(?:(?:a|an|any|some|the)\s+)?(?:books?\s+{_ABOUT}\s+)?(?P<topic>.+)", builtin.BOOKS_FIND),
    (rf"\b(?:find|look\s+up|search\s+for)\s+(?P<topic>.+?)\s*{_MY}", builtin.BOOKS_FIND),
))
MAX_QUERY_CHARS = 200


# A question about one named book. "Hamlet" alone could be a play, a film or a cat, so the word book, author or "wrote the book" is needed.
_WORK = r"[\"'“”‘’]?(?P<topic>.+?)[\"'“”‘’]?"
_TITLED = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"^(?:who(?:'s|\s+is|\s+are|\s+was|\s+were)\s+)?(?:the\s+)?(?:authors?|writers?)\s+(?:of|for)\s+(?:the\s+|my\s+)?(?:e-?book\s+|book\s+)?{_WORK}(?:\s+book)?$",
    rf"^who\s+(?:wrote|has\s+written)\s+(?:the\s+|my\s+)?(?:e-?book|book)\s+{_WORK}$",
    rf"^who\s+(?:wrote|has\s+written)\s+(?:the\s+|my\s+)?{_WORK}\s+book$",
    rf"^(?:find|open|show(?:\s+me)?|look\s+up|do\s+(?:i|we)\s+have|have\s+i\s+got)\s+(?:the\s+|my\s+|a\s+)?(?:e-?book|book)\s+(?:called\s+|titled\s+|named\s+)?(?!{_ABOUT}\b){_WORK}$",
    rf"^(?:find|open|show(?:\s+me)?|look\s+up|do\s+(?:i|we)\s+have|have\s+i\s+got)\s+(?:the\s+|my\s+)?(?!(?:me|us|a|an|some|any|another)\b){_WORK}\s+(?:e-?book|book)$",
))
_OPENING = re.compile(r"^\s*(?:(?:hey|hi|ok|okay)\s+vox\b[\s,]*)?(?:(?:please|can you|could you|would you|will you)[\s,]+)*(?:tell\s+me\s+)?", re.IGNORECASE)


def titled(request: str) -> str | None:
    """The book a request names ("who is the author of AI-Powered Search"), or None."""
    said = _OPENING.sub("", " ".join(request.split()), count=1).strip(" .,?!")
    for shape in _TITLED:
        if m := shape.match(said):
            return m["topic"].strip(" .,?!\"'")[:MAX_QUERY_CHARS].strip() or None
    return None


def web_search(request: str) -> Call:
    return Call(builtin.WEB_SEARCH, {"query": " ".join(request_topic(request).split())[:500]})


def _library(request: str) -> Plan | None:
    said = " ".join(request.split())
    for shape, tool in _LIBRARY:
        if m := shape.search(said):
            topic = m.group("topic").strip(" .,?!\"'")[:MAX_QUERY_CHARS].strip()
            if topic:
                return Plan(LIBRARY, "bookhound", (Call(tool, {"query": topic, "limit": 5}),))
    if title := titled(request):
        return Plan(LIBRARY, "bookhound", (Call(builtin.BOOKS_FIND, {"query": title, "limit": 5}),))
    return None


def plan(request: str, *, search: bool = False) -> Plan | None:
    """`search`: nothing better will answer, so a request for something current is a web search."""
    found = _sum(request) or _library(request)
    if found is None and search:
        topic = " ".join(request_topic(request).split())[:500]
        found = Plan(WEB, "researcher", (Call(builtin.WEB_SEARCH, {"query": topic}),)) if topic else None
    return found


def is_search(request: str) -> bool:
    return delegation_signal(request) is not None


def only_the_web(request: str) -> bool:
    """One plain look on the web: nothing of the person's own is asked about, and no change is asked for."""
    own = ("books", "calendar", "mail", "reminder")
    return plan(request) is None and not asks_change(request) and not any(_FAMILIES[f].search(request) for f in own)


# ── the tools a request permits ──────────────────────────────────────────────


def _words(*words: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{'|'.join(words)})\b", re.IGNORECASE)


# The first part of a tool's name -> the words of a request that call for it. Written by the operator.
_FAMILIES = {
    "web": _words("search", "look up", "online", "web", "internet", "news", "latest", "current(?:ly)?", "prices?"),
    "books": _words("books?", "library", "chapters?", "passages?", "authors?", "bookshelf"),
    "calendar": _words("calendars?", "schedule", "meetings?", "appointments?", "events?", "agenda", "free", "busy"),
    "mail": _words("e-?mails?", "mails?", "inbox", "gmail", "messages?", "newsletters?"),
    "reminder": _words("remind(?:ers?)?"),
    "weather": _words("weather", "forecast", "rain(?:ing)?", "snow(?:ing)?", "temperature", "umbrella", "sunny"),
    "maps": _words("directions?", "distance", "how far", "near(?:by|est)?", "route", "maps?"),
    "calc": _words("calculate", "work out", "percent", "per cent", "sum", "plus", "minus", "times", "divided?", "split"),
}
# The last part of a changing tool's name -> the words that ask for that change.
_CHANGES = {
    "create": _words("set", "add", "create", "make", "remind", "schedule", "book"),
    "cancel": _words("cancel", "remove", "delete", "drop"),
    "archive": _words("archive", "clean(?: ?up)?", "tidy", "clear"),
    "trash": _words("trash", "delete", "bin", "throw away"),
    "label": _words("label", "tag"),
    "unlabel": _words("unlabel", "untag", "remove (?:the )?(?:label|tag)"),
}


def asks_change(text: str) -> bool:
    return any(shape.search(text) for shape in _CHANGES.values())


def _score(request: str, spec: ToolSpec) -> int:
    family, action = spec.name.split(".", 1)[0], spec.name.rsplit(".", 1)[-1]
    shape = _FAMILIES.get(family) or _words(re.escape(family))
    score = len(shape.findall(request))
    if spec.side_effect == "read":
        return score
    asked = (_CHANGES.get(action) or _words(re.escape(action))).search(request)
    return score + 1 if score and asked else 0


def permitted(request: str, specs: Iterable[ToolSpec]) -> list[ToolSpec]:
    """Best match first; ties keep the registry's order. A request that names no family of tools is a
    question for the web."""
    specs = list(specs)
    scored = [(score, spec) for spec in specs if (score := _score(request, spec))]
    if not scored:
        return [spec for spec in specs if spec.name == builtin.WEB_SEARCH]
    return [spec for _, spec in sorted(scored, key=lambda s: -s[0])]
