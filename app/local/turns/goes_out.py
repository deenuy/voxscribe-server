"""What of the words that were spoken goes to the web (privacy rule 11, VOX-GOL-010). Every search that the voice begins asks here.

    words(app, said)        what goes out, or "": then nothing is looked up, and the words are answered in conversation
    marked(app, said, made) the same when the reply model asks for it and words it
    changed(app, said)      the same for "actually, ...", while a look-up runs
    after(last, said)       the same for "and tomorrow?", which goes on with a question that went out before
    wish(answer)            the answer to a question that was put during a look-up, when it may be used in the search
    held(request)           the last look, where work is handed over: what did not come from here is asked about now

The rules are those of writing (ask/outward.py), and there is no second set. What a model writes never goes out in the place of what was said: the reply
model puts into its marker what it knows of the whole talk. In doubt nothing goes, and who asked for a search is told so (UNCLEAR).
"""
from __future__ import annotations

import logging
import re

from app.local.ask import nearby, outward
from app.local.ask.outward import UNCLEAR, Out, orders
from app.local.egress import rules
from app.local.feeds import movies
from app.local.turns import one
from app.local.voice.host import current_session

__all__ = ["UNCLEAR", "Out", "after", "changed", "held", "marked", "orders", "wish", "words"]

log = logging.getLogger("app.local.turns.goes_out")

# "Look it up", "yes, search the web for that": the question is the one before.
_POINTS_BACK = re.compile(r"^\W*(?:(?:yes|yeah|ok|okay|sure|please|vox|hey|then|just)\W+)*(?:(?:can|could|would|will) you )?(?:please )?(?:look (?:it|that|this) up|(?:search|check|google) (?:for )?(?:it|that|this)|(?:search|check|look) (?:on |in )?the (?:web|internet) for (?:it|that|this)|look (?:for )?(?:it|that|this))"
                          r"(?: up)?(?: (?:on|in) the (?:web|internet)| online)?(?: for me)?(?:\W+(?:please|vox|thanks))*\W*$", re.IGNORECASE)


def _said_before() -> list[str]:
    here = getattr(current_session(), "history", None) or ()
    return [str(m.get("content") or "") for m in here if m.get("role") == "user"]


def words(app, said: str) -> Out:
    if _POINTS_BACK.match(said):                # a yes, for the question that it is about and for nothing else
        rules.note(rules.YES)
        before = _said_before()
        return outward.aloud(before[-1], yes=True) if before else Out()
    if (town := nearby.town_said(said)) is not None and one.starts(app, said, getattr(current_session(), "session_id", None)):
        rules.note(rules.NEAR)
        return Out(outward.place(town))
    if nearby.asks(said) is not None:
        rules.note(rules.NEAR)
        return Out(outward.near(said, spoken=True))
    said = one.with_work(said, list(getattr(current_session(), "history", None) or ()))
    out = outward.aloud(said, known=one.of_a_film(said) or movies.wants_web(app, said))
    if out:
        rules.note(rules.ASKED if orders(said) else rules.NEEDS_A_SOURCE)
    else:
        log.info("turn: nothing of it goes to the web")
    return out


def changed(app, said: str) -> Out:
    """The words that change a look-up which runs ("actually, ...")."""
    return words(app, said) or outward.changes(said)


def marked(app, said: str, made: str, *, knows: bool) -> Out:
    """A look-up that the reply model asks for. It `knows` what was said before, or who the person is: then its words may hold that, and the
    person's own question goes. When it was given nothing but the question, its wording of it may go."""
    out = words(app, said)
    return Out(made) if out and not knows and not outward.beside(made) else out


def after(last: str | None, said: str) -> Out:
    """`last`: what went out for the question before."""
    more = outward.aloud(said, goes_on=True) if last else ""
    if more:
        rules.note(rules.GOES_ON)
    return Out(f"{last.rstrip(' .?!')}, {more}") if more else Out()


def wish(answer: str) -> str:
    return "" if outward.beside(answer) else answer


def held(request: str) -> Out:
    return request if isinstance(request, Out) else outward.aloud(request, yes=True) or outward.changes(request)
