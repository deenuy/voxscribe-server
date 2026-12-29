"""What is read back before a routine begins (VOX-RSP-002): what is looked for, when, which words leave this machine and to whom, where
it is told and how it ends. A model proposes the name, the task and the search words. It stores nothing. Only the person's yes to
this card does, and the card holds exactly what will be done."""
from __future__ import annotations

import logging
import re

from app.local.agents.models import ModelFailed
from app.local.ask import cards, prompts, web
from app.local.ask.lines import _lines
from app.local.ask.models import TASK, Models
from app.local.ask.routines import words
from app.local.tools import web_search

log = logging.getLogger("app.local.ask.routines.propose")

YES, NOW, NO = "routine_yes", "routine_now", "no"
SECONDS = 40
ABOUT_CHARS = 2_000
_LINE = re.compile(r"^(TITLE|TASK|SEARCH)\s*:\s*(.+)$", re.I)


async def prepare(models: Models, request: str, about: str, names: tuple[str, ...]) -> dict:
    """What the routine would be, as the card keeps it. The person reads the search words before anything is sent, so what they said
    about their goal may shape them. Their names, addresses and numbers are taken out all the same."""
    when, topic = words.when(request), words.topic(request)
    title, task, searches = "", "", []
    context = f"What they are after, in their own words:\n{about[-1_500:]}\n\n" if about else ""
    if not models.offline:
        try:
            for line in _lines(await models.ask("routine", f"{prompts.get('routine')}{TASK}{context}The person asks for:\n{topic}", timeout_s=SECONDS, most=160)):
                if m := _LINE.match(line.replace("**", "")):
                    kind, said = m[1].upper(), " ".join(m[2].split()).strip("\"' ")
                    if kind == "TITLE":
                        title = title or said.rstrip(".")[:80]
                    elif kind == "TASK":
                        task = task or said[:400]
                    elif len(searches) < 2 and (clean := web.clean(said, names)):
                        searches.append(clean)
        except ModelFailed as exc:
            log.warning("routine: not worded by a model error=%s", exc.code)
    title = title or _short(topic)
    return {"title": title, "task": task or topic[:1].upper() + topic[1:400], "searches": searches or [web.clean(topic, names) or topic[:100]],
            "about": about[:ABOUT_CHARS], "days": list(when.days), "at_minute": when.minute}


def _short(topic: str) -> str:
    """The first words of it, never cut inside one."""
    said = topic if len(topic) <= 60 else topic[:60].rsplit(" ", 1)[0]
    return said[:1].upper() + said[1:]


def detail(plan: dict) -> str:
    """The lines under the question."""
    when = words.When(tuple(plan["days"]), plan["at_minute"])
    sent = "; ".join(f"\"{s}\"" for s in plan["searches"])
    return (f"When: {when}\nWhat: {plan['task']}\nSent to {web_search.SENT_TO}: {sent}. The pages that are found are opened from your engine's computer\n"
            "Where: here in this conversation, with a notification\nUntil: you pause or delete it under Routines")


def card(plan: dict, question: str = "") -> dict:
    when = words.When(tuple(plan["days"]), plan["at_minute"])
    return cards.make(question or f"Shall I start \"{plan['title']}\"?", [(f"Yes, {when}", {"kind": YES, "routine": plan}), ("Not now", {"kind": NO})], detail=detail(plan))
