"""The plan of a question to the web, and of a routine: which searches, and what the person said that the answer has to fit. The other
steps of Ask are the same (nodes.py), so that an answer from the web is written from passages and each statement is compared with them."""
from __future__ import annotations

import logging
import re
from datetime import datetime

from app.local.agents.models import ModelFailed
from app.local.ask import prompts, web
from app.local.ask.lines import _lines
from app.local.ask.models import TASK, Models
from app.local.ask.state import State
from app.local.ask.tools.base import Call, passage
from app.local.egress import gate

log = logging.getLogger("app.local.ask.web_steps")

PLAN_S = 40
WEB_ANSWER_TOKENS = 320         # the most an answer from the web writes: a short version and at most three points
SOON_TOKENS = 90                # in a conversation: a sentence or two
SOON = "This came up in a friendly conversation. Answer in one or two short sentences and cite them. No \"Short version:\", no title, no list, and nothing that was not asked. When the passages speak of another thing of the same name, reply with exactly NOT_FOUND."
NOTHING = "I found nothing on the web that answers this."
NOTHING_NEW = "Nothing new today."
NOT_LOOKED = "I could not look this time. The line below says why."


async def searches(models: Models, asked: str, before: list[str], now: datetime, *, timeout_s: float) -> list[tuple[str, str]]:
    """(words, what they are for) of each search. `before`: earlier requests to the web, for one that points back to them."""
    if not models.offline:
        about = "\n\n".join(filter(None, ("Earlier requests:\n" + "\n".join(before[-2:]) if before else "", f"The request:\n{asked}")))
        try:
            said = await models.ask("web_plan", f"{prompts.get('web_plan', year=str(now.year))}{TASK}{about}", timeout_s=timeout_s, most=120)
            found = [(w.strip(" \"'`"), p.strip()) for line in _lines(said) if "|" in line for w, _, p in [re.sub(r"^(?:[-*]|\d[.)])\s+", "", line).partition("|")]]
            if found := [(w, p or w) for w, p in found if len(w.split()) > 1][:web.MOST_SEARCHES]:
                return found
        except ModelFailed as exc:
            log.warning("ask: no plan for the web error=%s", exc.code)
    return [(asked, asked)]


def calls(found: list[tuple[str, str]]) -> list[Call]:
    return [Call(tool=web.TOOL, why=f"look for {part}"[:300], query=words[:300]) for words, part in found]


def told(look) -> list[dict]:
    """What the person said about themselves in this conversation, as a passage that can be cited like the others. It is read by the
    model here and goes into no search."""
    if not look.said:
        return []
    return [passage(web.TOLD, "conversation", look.thread, "What you told me", look.said[:1_500], threadId=look.thread) | {"beside": web.TOLD}]


async def plan(d, s: State, empty: dict) -> State:
    look = d.look
    if web.TOOL not in d.survey.usable():
        source = d.survey.of(web.TOOL)
        if source is not None:
            d.tell(source.notice())
        d.step("plan", "That needs the web, and it cannot be used now")
        return {**empty, "fixed": ""}
    if look.routine is not None:
        found = [(words, look.routine.task) for words in look.routine.searches]
        parts = [look.routine.task]
    else:
        d.begin("Choosing what to search for")
        # A short question is its own search words: nothing is added to it by a model, and it is two seconds sooner.
        found = [(look.question, look.question)] if look.soon else await searches(d.models, look.question, look.before, look.now, timeout_s=PLAN_S)
        parts = list(dict.fromkeys(part for _, part in found))
    d.counted = {"of": "code" if look.routine is not None or look.soon or d.models.offline else "model"}
    d.step("plan", f"Searching the web for {len(found)} {'thing' if len(found) == 1 else 'things'}", parts=parts)
    return {**empty, "question": look.question, "simple": look.routine is not None, "parts": parts, "calls": calls(found), "evidence": told(look),
            # Up to three searches side by side, and then it is written: a model that is asked what is missing costs more than it finds.
            "judged": list(range(len(parts)))}


def not_recorded(d) -> str:
    """The answer when something was not asked because nobody could write it down, or "". The answer says it, so the notice beside it does not."""
    if gate.NOT_RECORDED not in d.look.failed.values():
        return ""
    d.notices = {key: n for key, n in d.notices.items() if n.code != gate.NOT_RECORDED}
    return gate.LINE


def nothing(d, s: State) -> str | None:
    """The answer when no page was found, or None: there is something to write from."""
    if any(e["kind"] == web.KIND for e in s["evidence"]):
        return None
    if web.SOURCE in d.look.failed:              # that is no "nothing new": nobody looked
        return not_recorded(d) or NOT_LOOKED
    return NOTHING_NEW if d.look.routine is not None else NOTHING


def cite_the_short_version(answer: str, found: list[dict]) -> None:
    """The first lines sum up what follows and often have no citation. They are held against every page that the answer cites."""
    head = re.sub(r"\s+", " ", answer.split("\n\n", 1)[0]).replace("**", "")
    every = sorted({r for c in found for r in c["refs"]})
    for c in found:
        if every and not c["refs"] and c["text"] in head:
            c["refs"] = every[:6]


_SHORT = ((r"\bU\.\s?S\.(?:\s?A\.)?", "US"), (r"\bU\.\s?K\.", "UK"), (r"\bE\.\s?U\.", "EU"), (r"\be\.\s?g\.,?", "for example"), (r"\bi\.\s?e\.,?", "that is"),
          (r"\b(Inc|Ltd|Corp|Co|vs|approx|No|Dr|Mr|Mrs|Ms|St)\.(?=\s)", r"\1"))


def tidy(answer: str) -> str:
    """Abbreviations without their full stops. A sentence is what is checked and what is taken out, and "a U.S. employer" was cut in two."""
    for pattern, plain in _SHORT:
        answer = re.sub(pattern, plain, answer)
    return answer


def without(answer: str, bad: list[dict]) -> str:
    """The answer without the sentences that no page backs. Code takes them out, so no second draft is waited for."""
    wrong = {c["text"] for c in bad}
    kept: list[str | None] = []                     # None: a line that is gone
    for line in answer.split("\n"):
        mark = re.match(r"\s*(?:[-*+]|\d+[.)])\s+", line)
        body = line[mark.end():] if mark else line
        pieces = re.split(r"(?:(?<=[.!?])|(?<=[.!?]\*\*))\s+(?!\[)", re.sub(r"([.!?])\s*((?:\[\d+(?:,\s*\d+)*\]\s*)+)", r" \2\1 ", body).strip())
        good = [p for p in pieces if re.sub(r"\s*\[[\d,\s]+\]", "", p.replace("**", "")).strip() not in wrong]
        if len(good) == len(pieces):
            kept.append(line)
        elif any(re.search(r"\w", re.sub(r"\*\*[^*]+\*\*", "", p)) for p in good):      # more than its bold title is left
            kept.append((mark[0] if mark else "") + " ".join(good).strip())
        else:
            kept.append(None)
    out: list[str] = []
    for i, line in enumerate(kept):
        if line is not None and re.fullmatch(r"\s*(?:#+\s*.+|\*\*[^*]+\*\*:?\s*)", line):      # a title whose text is gone goes with it
            after = [x for x in kept[i + 1:] if x is None or x.strip()]
            under = after[: next((n for n, x in enumerate(after) if x is not None), len(after)) + 1]
            if None in under and (len(under) == under.count(None) or re.fullmatch(r"\s*(?:#+\s*.+|\*\*[^*]+\*\*:?\s*|[-*+]\s+\*\*.*)", under[-1])):
                continue
        if line is not None:
            out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def writer(look) -> str:
    return "roundup" if look.routine is not None else "web_write"


def asked(look) -> str:
    """What the writer is asked. A routine is asked for its task, and not for its name."""
    return look.routine.task if look.routine is not None else look.question


