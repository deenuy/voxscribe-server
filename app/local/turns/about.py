"""Words typed on a tool's own page are about that tool (VOX-TLS-028): `about` of POST /v1/voice/turns, a tool's id.

    owner, _ = belongs(app, about)      whose record is it: only that tool's rules are asked (turns/router.py)
    wordings(about, said)               the words, and how else they can be meant on that page
    cannot(app, about)                  what is said when the tool has no answer

It only narrows. The rules, the permissions, the previews and the gate are those of any other turn; a record that the words would
not have reached without it still needs its own words, its own yes and its own network decision. A question that the tool cannot
answer goes nowhere else: not to another tool, not to the web, not to a model.

Pure, apart from reading the list of connectors that the person added.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator

from app.local.connectors.added import Added, AddedConnectors
from app.local.tool_graphs import weather
from app.local.tool_pages import page
from app.local.tool_pages.added import PREFIX
from app.local.tools.builtin import TOOLS, tool_key
from app.local.voice import apple_dialog, reminder_dialog, things_dialog

ROUTE = "about"
CANNOT = "I can't answer that with {name}."
TRY = "You could ask: {example}"
NOT_KNOWN = "I don't have that tool."

Owns = Callable[[str], bool]

_KEY = {tool.id: key for key, tool in TOOLS.items()}
_REMINDED = re.compile(r"\bremind(?:ers?)?\b", re.IGNORECASE)


def owns(about: str) -> Owns:
    """Whether a record is one of this tool's."""
    return lambda record: TOOLS[tool_key(record)].id == about


def wordings(about: str, said: str) -> Iterator[str]:
    """On the page of Things nobody says "in Things", and on the weather's a town is a question."""
    yield said
    bare = said.rstrip(" .?!")
    key = _KEY.get(about)
    if key == "things":
        yield f"{bare} in Things"
    elif key == "apple" and _REMINDED.search(bare):
        yield f"{bare} in my Apple Reminders"
    elif key == "weather" and weather.answers(bare):
        yield f"weather in {bare}"


# The dialogs that act on a person's word, by the name the router has for each, and the record that some words ask for.
RECORDS: dict[str, Callable[[str], str | None]] = {
    "things": lambda said: found.tool if (found := things_dialog.match(said)) else None,
    "apple": lambda said: found.tool if (found := apple_dialog.match(said)) else None,
    "reminders": lambda said: reminder_dialog.record_of(said),
}


async def connector(app, about: str) -> Added | None:
    if not about.startswith(PREFIX):
        return None
    return next((c for c in await AddedConnectors.for_app(app).all() if f"{PREFIX}{c.id}" == about), None)


def cannot(about: str, added: Added | None = None) -> list[str]:
    if added is not None:
        return [CANNOT.format(name=added.title)]
    if about not in _KEY or about not in page.PROFILES:
        return [NOT_KNOWN]
    example = next((e.text for e in page.PROFILES[about].examples if e.effect == "read"), "")
    return [CANNOT.format(name=TOOLS[_KEY[about]].name), *([TRY.format(example=example)] if example else [])]
