"""The last sentence of a spoken answer (VOX-PSN-008): a short warm close, and now and then an offer that a "yes" carries out.

    "... She helps people plan their working life. Want me to check that on the web?"      a yes looks it up, a no ends it
    "... Twelve degrees, and dry until evening. Hope that helps, Mara."                     nothing is offered

It is said only in the personal product, with VOXSCRIBE_WARMTH on and the greeting Warm, and never
  - after a question, a read-back or an offer of something else: the person is to answer that;
  - after small talk, the time, a refusal, or a tool that did not work: the row of every call of the turn must say that it did;
  - after an answer that was cut short, or to words about something hard.

The sentences are fixed templates (personal_style/warmth.py). The router adds one after the answer, so it passes the gate like
every sentence, and it is never cut from the answer's own words. An offer waits for one turn of its conversation, for a short time.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from app.local.ask import general, talk
from app.local.personal_style import warmth
from app.local.personal_style.store import spoken_closing
from app.local.tools import audit
from app.local.tools import runtime as tool_runtime
from app.local.tools.builtin import WEB_SEARCH
from app.local.voice import spoken_time as st

ROUTE = "closer"
OFFER_WINDOW = timedelta(seconds=20)
ENDED_LINE = "Okay."
OF_THE_MODEL = ("llm", "pre_stream")        # who answered: the reply model, from what it knows
QUIET = ("clock", "cancel", "approval")     # answers that need no close
BETWEEN_OFFERS = 3                          # answers from one offer to the next: an offer after every answer is a nuisance


class SpokenCloser:
    """One per delegate, like the dialogs. What is kept goes with its session."""

    def __init__(self, app) -> None:
        self._app = app
        self._open: dict[str, str] = {}         # session -> the question whose offer waits for an answer
        self._count: dict[str, int] = {}        # closes said in the session
        self._offered: dict[str, int] = {}      # the count at its last offer
        self._named: set[str] = set()           # sessions whose last close named the person

    def answered(self, session_id: str, text: str, waited: timedelta | None) -> str | None:
        """What to look up after a yes, "" after a no, and None when the turn is about something else. Either way the offer is over."""
        question = self._open.pop(session_id, None)
        if question is None or (waited is not None and waited > OFFER_WINDOW):
            return None
        kind, more = st.classify_reply(text)
        if more or kind not in (st.ReplyKind.YES, st.ReplyKind.NO):
            return None
        return f"search the web for {question.rstrip('?!. ')}" if kind is st.ReplyKind.YES else ""

    async def line(self, session_id: str, turn_id: str | None, asked: str, source: str, last: str) -> str | None:
        """What to say after the answer that ended with `last`, or None."""
        if last.rstrip().endswith("?") or source in QUIET or talk.in_danger(asked):
            return None
        name = await spoken_closing(self._app)
        if name is None:
            return None
        of_the_model = source in OF_THE_MODEL
        if not (general.fits(asked) if of_the_model else await self._all_worked(turn_id)):
            return None
        n = self._count[session_id] = self._count.get(session_id, -1) + 1
        if of_the_model and n - self._offered.get(session_id, -BETWEEN_OFFERS) >= BETWEEN_OFFERS and await self._can_search():
            self._offered[session_id], self._open[session_id] = n, asked
            self._named.discard(session_id)
            return warmth.spoken("web", n)
        name = "" if session_id in self._named else name
        (self._named.add if name else self._named.discard)(session_id)
        return warmth.spoken("close", n, name)

    async def _can_search(self) -> bool:
        return WEB_SEARCH in {spec.name for spec in await tool_runtime.offered(self._app)}

    async def _all_worked(self, turn_id: str | None) -> bool:
        """Whether this turn used a tool, and every call of it worked."""
        if turn_id is None:
            return False
        async with self._app.state.store.pool.connection() as conn:
            row = await (await conn.execute("SELECT bool_and(status = %s) FROM tool_calls WHERE turn_id = %s", (audit.EXECUTED, turn_id))).fetchone()
        return bool(row and row[0])

    @staticmethod
    def without(history: Sequence[dict] | None) -> list[dict] | None:
        """The conversation as the reply model may see it: without our closes, or it would learn to say them itself."""
        return [m | {"content": warmth.unclosed(m["content"])} if m.get("role") == "assistant" else m for m in history] if history else None

    def has_pending(self, session_id: str) -> bool:
        return session_id in self._open

    def session_closed(self, session_id: str) -> None:
        for kept in (self._open, self._count, self._offered):
            kept.pop(session_id, None)
        self._named.discard(session_id)

    def forget(self) -> None:
        for kept in (self._open, self._count, self._offered, self._named):
            kept.clear()


__all__ = ["SpokenCloser"]
