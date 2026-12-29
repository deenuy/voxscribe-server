"""What Vox can do for what the person wants to reach, and a question where to start (VOX-GOL-002). No source is looked at: what
is needed was just said.

A model words it. Code decides what may be offered: every line names an ability of `abilities`, which is made from what is
connected now, and a line with another one is left out. So nothing is promised that Vox cannot do. Each line passes the
policy's gate. When the model does not answer, code offers the same abilities in fixed words.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from app.local.agents.models import ModelFailed
from app.local.ask import aims, cards, prompts
from app.local.ask.models import TASK, Models
from app.local.ask.survey import Survey

log = logging.getLogger("app.local.ask.offer")

SECONDS = 60
MOST_LINES, MOST_OPTIONS = 6, 4
END = "This runs on your own computers and goes on while you are away. Nothing goes out without you."
ACK = "Let me lay out how I can help."

OWN = "own"             # what the person keeps: an ordinary question
_ABILITIES = {
    aims.RESEARCH: ("web_search", "look something up on the web, read the pages, and come back with a short answer and its sources"),
    aims.ROUTINE: ("web_search", "look on the web every day or on chosen days and show only what is new, by itself"),
    aims.WORK: ("web_search", "do a longer piece of work by itself in about ten minutes and bring back a finished page: a report on checked ideas or on any subject, product requirements with a clickable prototype, a technical build plan, or a launch kit"),
    aims.DRAFT: (None, "write a text for them to check and copy: a profile, a letter, a pitch, a plan, questions to practise with. Nothing is sent"),
}
_KEPT = {"apple-calendar-and-reminders": "their calendar and reminders", "things": "their to-dos", "book_library": "their own books"}
# Said by code when no model answers.
_PLAIN = {
    aims.RESEARCH: ("Look things up", "I can search the web, read the pages and give you a short answer with its sources.", "Look something up on the web for me"),
    aims.ROUTINE: ("Watch for what is new", "I can look every morning and show you only what is new.", None),
    aims.WORK: ("Do the longer work", "I can research a subject and bring you a report with its sources.", "Write a full report on what I want to do"),
    aims.DRAFT: ("Write a first version", "I can write a text for you to check and copy. Nothing is sent.", "Draft a short text about me"),
    OWN: ("Find what you keep", "I can look through what you keep here and tell you what it says.", None),
}


_RHYTHM = re.compile(r"\b(?:every|each|in|within) (?:two|2) weeks\b|\bfortnight(?:ly)?\b|\bbi-?weekly\b|\b(?:14|fourteen) days?\b|\btwo-week\b", re.I)
_BUILDS = re.compile(r"\b(?:ship|launch|build|release|products?|prototypes?|apps?|startups?|mvp)\b", re.I)
# One round of two weeks, split between Vox and the person. By code: a model now and then forgets a day or gives itself what only a person can do.
_ROUND = (("Days 1 to 2, research.", "I check ideas against what investors ask for, their market, rivals and funding, and bring you the best three."), ("Day 3, you choose one.", "I ask you which."),
          ("Days 4 to 5, requirements and screens.", "I write what it has to do and make a clickable prototype. You read both and say what to change."), ("Days 6 to 12, you build.", "I do the side work: the build plan, test data in the screens, the readme."),
          ("Days 13 to 14, launch.", "I prepare the posts and who should see it. You send them."))
FIRST_IDEAS = "Research and validate three product ideas for me"


@dataclass(frozen=True)
class Offer:
    text: str
    card: dict | None
    by_code: bool = False


def abilities(survey: Survey) -> dict[str, str]:
    """What can be offered now."""
    ready = {s.id for s in survey.sources if s.usable}
    found = {name: about for name, (needs, about) in _ABILITIES.items() if needs is None or needs in ready}
    if kept := [words for key, words in _KEPT.items() if key in ready]:
        found[OWN] = f"look through what they keep: {', '.join(kept)}"
    return found


def not_connected(survey: Survey) -> list:
    """What would help and is not set up, for a line under the offer: the first two."""
    return [s for s in survey.sources if not s.own and s.state in ("needs_setup", "off")][:2]


async def make(models: Models, survey: Survey, said: str, talk: str, about: str, does: bool, say: Callable[[str], None], fine: Callable[[str], bool]) -> Offer:
    """`talk`: what was said before in this conversation. `about`: what is remembered about the person, in their own words.
    `does`: a routine of this conversation goes on already, so none is offered. `say` is given each piece of the answer when it is ready."""
    can = abilities(survey)
    if does:
        can.pop(aims.ROUTINE, None)
    if models.offline:
        return _plainly(can, say)
    values = {"abilities": "\n".join(f"{name}: {what}" for name, what in can.items()), "names": ", ".join(can), "more": "" if OWN in can else " or their calendar"}
    task = "\n\n".join(filter(None, (f"Earlier in this conversation:\n{talk}" if talk else "", f"What they told you before about themselves:\n{about}" if about else "", f"They say now:\n{said}")))
    reader = _Reader(can, say, fine)
    try:
        async for word in models.stream("offer", f"{prompts.get('offer', **values)}{TASK}{task}", timeout_s=SECONDS):
            reader.more(word)
    except ModelFailed as exc:
        log.warning("ask: the offer was not finished error=%s", exc.code)
    reader.end()
    if len(reader.lines) < 2:
        return _plainly(can, say, begun=bool(reader.text))
    if in_rounds := aims.WORK in can and _RHYTHM.search(f"{said} {talk}") is not None and _BUILDS.search(f"{said} {talk}") is not None:
        reader.show("\n\nOne round of two weeks, as I would split it:\n" + "".join(f"\n- **{when}** {what}" for when, what in _ROUND))
    # A model that forgot the options gave titles: they are the same things to press.
    options = reader.options or reader.titles[:MOST_OPTIONS]
    if in_rounds:
        options = [(FIRST_IDEAS, {"kind": aims.WORK, "ask": FIRST_IDEAS}), *(o for o in options if o[1]["kind"] != aims.WORK)][:MOST_OPTIONS]
    card = cards.make(reader.ask or "Where should I start?", options)
    say(f"\n\n{END}")
    return Offer(f"{reader.text}\n\n{END}", card)


class _Reader:
    """The lines of the model as they come, each shown when it is whole."""

    def __init__(self, can: dict[str, str], say: Callable[[str], None], fine: Callable[[str], bool]) -> None:
        self._can, self._say, self._fine = can, say, fine
        self._rest, self.text, self.ask = "", "", ""
        self.lines: list[str] = []
        self.titles: list[tuple[str, dict]] = []
        self.options: list[tuple[str, dict]] = []

    def more(self, words: str) -> None:
        self._rest += words
        while "\n" in self._rest:
            line, self._rest = self._rest.split("\n", 1)
            self._line(line)

    def end(self) -> None:
        self._line(self._rest)
        self._rest = ""

    def show(self, piece: str) -> None:
        self.text += piece
        self._say(piece)

    def _line(self, line: str) -> None:
        line = re.sub(r"^(?:[-*•]|\d+[.)])\s+", "", line.strip()).replace("**", "").strip()
        head, colon, rest = line.partition(":")
        if colon and head.strip().upper() == "HI" and not self.text:
            if (hello := _clean(rest)) and self._fine(hello):
                self.show(f"{hello}\n\nHere's what I can take off your plate:\n")
            return
        if colon and head.strip().upper() in ("ASK", "START"):
            self.ask = _clean(rest)[:cards.QUESTION_CHARS]
            return
        parts = [_clean(x) for x in line.split("|")]
        if len(parts) < 2 or (ability := parts[0].lower().strip("[]() ")) not in self._can:
            return
        if self.ask:
            text = parts[1].rstrip(".")
            if 2 <= len(text.split()) <= 14 and len(self.options) < MOST_OPTIONS and self._fine(text) and text.casefold() not in {t.casefold() for t, _ in self.options}:
                self.options.append((text[:1].upper() + text[1:], {"kind": ability}))
        elif len(parts) > 2 and len(self.lines) < MOST_LINES:
            title, what = parts[1].strip(" .:"), " ".join(parts[2:])
            if title and what and self._fine(what):
                if not self.text:
                    self.show("Here's what I can take off your plate:\n")
                self.lines.append(ability)
                self.titles.append((title, {"kind": ability, "ask": f"{title}: {what}"}))
                self.show(f"\n- **{title}.** {what if what[-1] in '.!?' else what + '.'}")


def _clean(text: str) -> str:
    return " ".join(text.replace("[", "(").replace("]", ")").split()).strip("\"' ")


def _plainly(can: dict[str, str], say: Callable[[str], None], *, begun: bool = False) -> Offer:
    rows = [(name, *_PLAIN[name]) for name in can if name in _PLAIN]
    text = "Here's what I can take off your plate:\n" + "".join(f"\n- **{title}.** {what}" for _, title, what, _ in rows) + f"\n\n{END}"
    say(("\n\n" if begun else "") + text)
    return Offer(text, cards.make("Where should I start?", [(words, {"kind": name}) for name, _, _, words in rows if words]), by_code=True)
