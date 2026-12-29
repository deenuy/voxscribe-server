"""The second look (VOX-WRK-013). Code has checked what can be counted before; here a model judges what cannot, against questions with a bar, and
says what to change. The step that calls it routes with Command: once more with that advice, or on. Bounded, and what stays below the bar is told on the page.

The judge is the model of Ask with other instructions, because a second large model does not fit beside it on the engine's machine. evals/work compares it with
what a person says.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from app.local.ask.work import evidence as e
from app.local.ask.work.desk import Desk
from app.local.ask.work.forms import form, number, text
from app.local.ask.work.schema import Critique
from app.local.graph_library import Command

IDEA = {"fit": "does it need what this person has done for years, or could anybody do it", "need": "do the facts below show that a buyer has this problem and pays for it", "own": "is it different from the firms that are named",
        "possible": "can one person show it working in two weeks"}
STORIES = {"testable": "can each acceptance be checked with a yes or no or a number", "whole": "do the stories lead from the first start to the result without a hole", "true": "does each story make sense for the person who has it", "small": "can the ones marked must be built by one person in two weeks"}
PLAN = {"order": "does each day build on the days before it, with the launch only at the end", "checkable": "could somebody else see at the end of each day whether it is done", "possible": "is it possible for one person", "whole": "does it build everything that the first version must have"}
REPORT = {"answers": "does it answer what was asked", "useful": "could the person decide something with it", "clear": "is it clear and free of repetition"}


async def judge(d: Desk, of: str, asked: dict[str, str], shown: str, bar: float) -> Critique:
    made = await d.fill("judge", "You judge the work of a colleague before the client sees it. You are fair and exact: 1 no, 2 hardly, 3 partly, 4 yes with a small fault, 5 yes without a fault. Use the whole scale, and judge each question by itself.",
                        f"{shown}\n\nGive points from 1 to 5 for each question:\n" + "\n".join(f"- {k}: {q}?" for k, q in asked.items()) + "\nThen in one or two sentences the change that would help most, naming what exactly.",
                        form(**{k: number(1, 5, whole=True) for k in asked}, words=text(360)), most=300)
    scores = {k: 5 if d.offline else made[k] for k in asked}
    mean = round(sum(scores.values()) / len(scores), 1)
    return Critique(of=of, scores=scores, mean=mean, bar=bar, passed=mean >= bar and min(scores.values()) > 1, words=made["words"])


def second_look(of: str, asked: dict[str, str], shown: Callable[[Desk], str], *, again: str, onward: str) -> Callable[[Desk], Awaitable[object]]:
    """A step that sends the work back to `again` once when it is below the bar, and on to `onward` otherwise."""
    async def look(d: Desk):
        bar, before = e.CHECKLISTS.rigor[d.made.get("rigor") or e.PLAN].bar, d.made.get("critiques", {}).get(of)
        found = await judge(d, of, asked, shown(d), bar)
        better = before is None or found.mean >= before["mean"]
        d.made.setdefault("critiques", {})[of] = found.model_dump() if better else before
        if found.passed or before is not None:
            d.made["advice"] = ""
            if not found.passed:
                d.decided(f"Second look at {of}: {max(found.mean, before['mean'] if before else 0)} of 5, below the bar of {bar}. I kept it and say so.")
            else:
                d.decided(f"Second look at {of}: {found.mean} of 5, over the bar of {bar}.")
            return lambda changed: Command(update=changed, goto=onward)
        d.made["advice"] = found.words
        d.decided(f"Second look at {of}: {found.mean} of 5, below the bar of {bar}. I wrote it once more: {found.words}")
        return lambda changed: Command(update=changed, goto=again)
    look.__name__ = f"look_at_{of.replace(' ', '_')}"
    return look


def below(d: Desk) -> list[str]:
    """What stayed below the bar, for the page."""
    return [f"My second look gave {c['of']} {c['mean']} of 5, below the bar of {c['bar']}. {c['words']}" for c in d.made.get("critiques", {}).values() if not c["passed"]]
