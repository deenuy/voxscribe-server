"""Which skill a request asks for (VOX-SKL-001), by rule and never by a model: a model chooses a way of working by itself only after a recorded pass (VOX-OBS-007).

    /Company research Combly                         its title after a slash. The first words of the title are enough when only one skill has them
    use the company research skill for Combly        its title and the word skill
    Research the company Combly                      words that the skill itself names under `when`, in a request that asks for something
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.local.ask.skills.format import Skill
from app.local.ask.work import kinds

_LINK = re.compile(r"^\s*\[([^\]]{3,80})\]\([^)]*\)")           # a skill copied from elsewhere comes as a link: only its words count


@dataclass(frozen=True)
class Found:
    skill: Skill
    on: str                 # what to work on; empty: the request does not say
    named: bool             # by its title, and not only by words it answers to


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def find(text: str, skills: Sequence[Skill]) -> Found | None:
    said = " ".join(text.replace("’", "'").split())
    if said.startswith("/"):
        return _slash(_LINK.sub(r"\1", said[1:]), skills)
    for s in sorted(skills, key=lambda s: -len(s.title)):
        if m := re.search(rf"\b(?:use|with|run|start|apply|follow)\b(?:\s+\w+){{0,2}}?\s+[\"']?{re.escape(s.title)}[\"']?(?:\s+skill)?\b", said, re.I):
            return Found(s, _rest(said, m), True)
    if not kinds.asks_for_something(said):
        return None
    hits = [(len(w), s) for s in skills for w in s.when if re.search(rf"\b{re.escape(w)}\b", said, re.I)]
    return Found(max(hits, key=lambda h: h[0])[1], said, False) if hits else None


def _rest(said: str, m: re.Match) -> str:
    left = f"{said[:m.start()]} {said[m.end():]}"
    return re.sub(r"^(?:\s|please|vox|and|can you|could you|to|for|on|about|:|,|-|\.)+", "", left, flags=re.I).strip()


def _slash(said: str, skills: Sequence[Skill]) -> Found | None:
    """The skill that shares the most first words with it, when that is one."""
    given, best = [(m[0].casefold(), m.end()) for m in re.finditer(r"\w+", said)], []
    for s in skills:
        title, n = _words(s.title), 0
        while n < min(len(title), len(given)) and title[n] == given[n][0]:
            n += 1
        if n and (n == len(title) or n > 1 or len(title[0]) > 3):
            best.append((n, s))
    if not best:
        return None
    n, skill = max(best, key=lambda b: b[0])
    if sum(b[0] == n for b in best) > 1:
        return None
    return Found(skill, re.sub(r"^[\s:,.\-]+(?:(?:for|on|about)\s+)?", "", said[given[n - 1][1]:]).strip(), True)
