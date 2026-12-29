"""Which long work a request asks for, told by rules (VOX-WRK-001), and what is said when it begins. Imports nothing, so that Ask's rules can ask it."""
from __future__ import annotations

import re

IDEAS, REPORT, PRD, PROTOTYPE, SPEC, LAUNCH = "ideas", "report", "prd", "prototype", "spec", "launch"
SKILL = "skill"             # done as a skill says (app/local/ask/skills/). No rule here tells it: find.py does
KINDS = (IDEAS, REPORT, PRD, PROTOTYPE, SPEC, LAUNCH)
NEEDS_WEB = (IDEAS, REPORT, LAUNCH)

_I = re.IGNORECASE
_ASKED_FOR = re.compile(r"^(?:(?:please|vox|voxscribe|hey|ok|okay|yes|so|now|then|great|can you|could you|would you|will you|let's|and|also|next)[\s,]+)*"
                        r"(?:i(?:'d| would) (?:also )?like|i (?:also )?(?:want|need)(?! to (?:know|see|understand|hear|ask))|we need|write|make|create|draft|prepare|build|research|validate|find|design|develop|give|turn|start|do|sketch|draw|rank|come up|help me|put together|generate|produce|work out|go deep|plan|show me|get me|investigate|analy[sz]e|compare)\b", _I)
_IDEAS = re.compile(r"\b(?:startup|product|business|company|saas|side[- ]project|project|app|venture)(?:'s)? (?:ideas?|wedges?|opportunit\w+)\b|\b(?:top|best) (?:two|three|four|five|\d) (?:\w+ ){0,4}ideas\b|\bideas (?:for|to) (?:build|start|launch|a (?:startup|product|company|business))\b", _I)
_PRD = re.compile(r"\bPRDs?\b|\b(?:product|software) (?:requirements?|spec(?:ification)?s?)\b|\brequirements document\b", _I)
_PROTOTYPE = re.compile(r"\b(?:mock-?ups?|prototypes?|wireframes?|clickable (?:screens?|demo))\b", _I)
_SPEC = re.compile(r"\b(?:technical|build|agent|architecture|implementation|engineering) (?:spec(?:ification)?s?|plan|blueprint|design)\b|\b(?:build|develop|design|create|spec out) (?:me )?(?:a|an|the|my|this) (?:[\w-]+ ){0,4}(?:agent|pipeline|backend|service)\b", _I)
_LAUNCH = re.compile(r"\blaunch (?:kit|posts?|package|plan|material)\b|\b(?:readme|posts?) and (?:launch|posts?|readme)\b", _I)
_REPORT = re.compile(r"\b(?:full|deep|detailed|in-depth|thorough|complete|long|proper) (?:\w+ )?(?:report|research|analysis|study|comparison)\b|\bdeep[- ]?dive\b|\bresearch report\b|\b(?:write|prepare|make|create|put together) (?:me )?an? (?:[\w-]+ ){0,3}report\b", _I)


def of(text: str) -> str | None:
    """The kind of work, or None: it is something else, such as a question about such a page."""
    # The sentences that ask for something: people often say first what it is about, and ask in the second one.
    said = " ".join(x for x in re.split(r"(?<=[.!?])\s+", " ".join(text.replace("’", "'").split())) if _ASKED_FOR.search(x))
    for kind, words in ((PRD, _PRD), (PROTOTYPE, _PROTOTYPE), (LAUNCH, _LAUNCH), (SPEC, _SPEC), (IDEAS, _IDEAS), (REPORT, _REPORT)):
        if words.search(said):
            return kind
    return None


def asks_for_something(text: str) -> bool:
    """Whether it asks for something to be made or found, and is no question about it."""
    return any(_ASKED_FOR.search(x) for x in re.split(r"(?<=[.!?])\s+", " ".join(text.replace("’", "'").split())))


_CHANGES = re.compile(r"^(?:(?:please|vox|ok|now|and|also|can you|could you)[\s,]+)*(?:change|revise|update|rework|adjust|redo|add|remove|replace|drop)\b.*\b(?:requirements?|prd|spec(?:ification)?|stories|story|plan|prototype|screens?|mock-?ups?|goals?)\b", _I)


def changes(text: str) -> bool:
    """Whether the person wants something changed in the requirements that wait for them."""
    return _CHANGES.search(" ".join(text.replace("’", "'").split())) is not None


_TITLES = {IDEAS: "Researching product ideas", REPORT: "Researching and writing a report", PRD: "Writing the requirements and the prototype", PROTOTYPE: "Making the clickable prototype", SPEC: "Writing the build plan", LAUNCH: "Preparing the launch kit"}
_MINUTES = {IDEAS: "ten", REPORT: "eight", PRD: "twelve", PROTOTYPE: "six", SPEC: "ten", LAUNCH: "six"}


def begins_skill(title: str, *, web: bool, parts: int, prototype: bool, minutes: int, waits: bool) -> str:
    first = "I read the web first and hold every statement against its page. Then I write" if web else "I write"
    screens = ", and draw screens that you can click through" if prototype else ""
    when = "It begins when the work before it is done, and takes" if waits else "It takes"
    return (f"I'm on it, with the skill **{title}**. {first} the page{f' in {parts} parts' if parts else ''}{screens}. What no page says I call unknown.\n\n"
            f"{when} about {minutes} minutes. You can go on asking me things, or close this. The result comes here and stays under Pages.")


def title(kind: str, name: str = "") -> str:
    return f"{_TITLES[kind]}{f' for {name}' if name else ''}"


def begins(kind: str, name: str, *, waits: bool) -> str:
    """What is said when it begins: what will come, from where, how long it takes, and what it will not have."""
    first = {IDEAS: "I'm on it. I read what investors ask for, where money goes and what people complain about, narrow it down, and check each idea on its own: its market, its rivals with their funding, and what one person can build in two weeks. "
                    "Databases behind a paywall, such as PitchBook's, are closed to me. I use public pages, say which ones did not open, and mark every estimate of mine.",
             REPORT: "I'm on it. I split the subject into parts, read the pages on each, and hold every statement against the page it comes from. What no page backs stays out.",
             PRD: f"{f'{name} it is. ' if name else ''}I'm starting on the requirements now, and then on clickable screens with made-up data, so that you can walk through it before you build.",
             PROTOTYPE: f"I'm starting on the clickable screens{f' for {name}' if name else ''} now, with made-up data.",
             SPEC: f"Good plan. I'm writing a build plan{f' for {name}' if name else ''}: its steps as a graph, what it remembers, tools, the stops where you decide, how it is tested, how it is run, and two weeks day by day, so that you can go straight to code.",
             LAUNCH: f"I'm preparing the launch kit{f' for {name}' if name else ''}: the readme, posts for you to check, a demo script and who should see it. I send and post nothing."}[kind]
    when = f"It begins when the work before it is done, and takes about {_MINUTES[kind]} minutes." if waits else f"It takes about {_MINUTES[kind]} minutes."
    return f"{first}\n\n{when} You can go on asking me things, or close this. The result comes here and stays under Pages."
