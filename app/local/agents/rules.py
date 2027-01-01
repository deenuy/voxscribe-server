"""What fixed rules decide about a request before any model reads it (VOX-AGT-005, VOX-AGT-011).

    plan(request, search=)      the tool calls a rule chose: a sum in one or more steps, a question for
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

from app.local import outgoing
from app.local.agents.library import steps, words
from app.local.agents.library.recent import Recent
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
    calls: tuple[Call, ...]     # for the library only the first of them
    ask: words.Ask | None = None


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
        step = re.sub(r",? please$", "", calc.digits_for_words(part.strip()).strip())
        found = next(((m, form, say) for shape, form, say in _FOLLOW if (m := shape.fullmatch(step))), None)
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


def _library(request: str, recent: Recent | None, *, here: bool = False) -> Plan | None:
    """The first call only: what follows depends on what comes back (library/steps.py)."""
    ask = words.read(request, recent, here=here)
    if ask is None:
        return None
    first = steps.step(ask, (), clean=lambda text: (text, False))
    return Plan(LIBRARY, "bookhound", (Call(first.tool, first.args),) if isinstance(first, steps.Look) else (), ask)


def web_search(request: str) -> Call | None:
    """The search for a request, or None when nothing of it may go: a remark beside the question stays here (ask/outward.py)."""
    topic = " ".join(request_topic(outgoing.question(request)).split())[:500]
    return Call(builtin.WEB_SEARCH, {"query": topic}) if topic else None


def plan(request: str, *, search: bool = False, recent: Recent | None = None, about: str | None = None) -> Plan | None:
    """`search`: nothing better will answer, so a request for something current is a web search.
    `recent`: what this conversation's last answer from the library was about.
    `about`: the tool whose page the request was typed on. Only that one is thought of, and never the web in its place."""
    if about is not None:
        return (_library(request, recent, here=True) if about == builtin.TOOLS["books"].id
                else _sum(request) if about == builtin.TOOLS["calc"].id else None)
    found = _sum(request) or _library(request, recent)
    if found is None and search:
        look = web_search(request)
        found = Plan(WEB, "researcher", (look,)) if look is not None else None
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
