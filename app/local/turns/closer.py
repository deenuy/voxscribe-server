"""The sentences around a spoken answer (VOX-PSN-008). The last one is a short warm close, and now and then an offer that a "yes" carries out.

    "... She helps people plan their working life. Want me to check that on the web?"      a yes looks it up, a no ends it
    "... Twelve degrees, and dry until evening. Hope that helps, Mara."                     nothing is offered

It is said only in the personal product, with VOXSCRIBE_WARMTH on and the greeting Warm, and never
  - after a question, a read-back or an offer of something else: the person is to answer that;
  - after a view on something they talk over: a film, love, faith, politics, an idea;
  - after small talk, the time, a refusal, or a tool that did not work: the row of every call of the turn must say that it did;
  - after an answer that says it found nothing or cannot say: "I found nothing about that. There you go." mocks the person;
  - after an answer that was cut short, or to words about something hard.

The sentences are fixed templates (personal_style/warmth.py). The router adds one after the answer, so it passes the gate like
every sentence, and it is never cut from the answer's own words. An offer waits for one turn of its conversation, for a short time.

When an answer has not begun after LATE_S, one line is said before it ("One moment, Mara."), if the person chose that: not in small talk and not to words
about something hard. text_reply.py says it, and only there is it known that nothing has come yet. The name is said at most once in a turn, not in
two turns in a row, and more seldom the longer they talk: nobody calls a friend by name in every sentence.
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta

from app.local import companion
from app.local.ask import general, outward, talk
from app.local.ask.outward import Out
from app.local.personal_style import store as style
from app.local.personal_style import warmth
from app.local.tools import audit
from app.local.tools import runtime as tool_runtime
from app.local.tools.builtin import WEB_SEARCH
from app.local.voice import spoken_time as st

ROUTE = "closer"
OFFER_WINDOW = timedelta(seconds=20)
ENDED_LINE = "Okay."
OF_THE_MODEL = ("llm", "pre_stream")        # who answered: the reply model, from what it knows
QUIET = ("clock", "cancel", "approval")     # answers that need no close
LATE_S = 0.9                                # so long an answer may take before the person hears that Vox is at it
_EMPTY = re.compile(r"\bfound (?:nothing|no)\b|\bnone (?:that|of (?:them|it|those))\b|\b(?:did|could|can|do|does|was|am|is)(?:n't|'t| not) (?:find|found|reach|open|read|get|see|know|have|tell|say|sure|able|answer|connected)\b"
                    r"|\bcannot\b|\bi'm not (?:sure|able|certain)\b|\bnothing (?:about|on|in|that)\b|\bno (?:idea|results?)\b|\b(?:not|isn't) (?:available|connected|set up)\b", re.IGNORECASE)
BETWEEN_OFFERS = 3                          # answers from one offer to the next: an offer after every answer is a nuisance


def empty(said: str) -> bool:
    """Whether an answer says that there is none. Rather one close too few than one after bad news."""
    return _EMPTY.search(said.replace("\u2019", "'")) is not None


class SpokenCloser:
    """One per delegate, like the dialogs. What is kept goes with its session."""

    def __init__(self, app) -> None:
        self._app = app
        self._open: dict[str, str] = {}         # session -> the question whose offer waits for an answer
        self._count: dict[str, int] = {}        # closes said in the session
        self._offered: dict[str, int] = {}      # the count at its last offer
        self._turn: dict[str, int] = {}         # turns of the session
        self._named: dict[str, int] = {}        # the turn that last named the person
        self._late: dict[str, int] = {}         # late lines said in the session
        self._times: dict[str, int] = {}        # how often a line of ours named the person

    def answered(self, session_id: str, text: str, waited: timedelta | None) -> str | None:
        """What to look up after a yes, "" after a no, and None when the turn is about something else. Either way the offer is over."""
        self._turn[session_id] = self._turn.get(session_id, 0) + 1
        question = self._open.pop(session_id, None)
        if question is None or (waited is not None and waited > OFFER_WINDOW):
            return None
        kind, more = st.classify_reply(text)
        if more or kind not in (st.ReplyKind.YES, st.ReplyKind.NO):
            return None
        return Out(f"search the web for {question.rstrip('?!. ')}") if kind is st.ReplyKind.YES else ""

    async def line(self, session_id: str, turn_id: str | None, asked: str, source: str, said: str) -> str | None:
        """What to say after the answer `said`, or None."""
        if said.rstrip().endswith("?") or source in QUIET or talk.in_danger(asked) or empty(said):
            return None
        name = await style.spoken(self._app)
        if name is None:
            return None
        of_the_model = source in OF_THE_MODEL
        if of_the_model and companion.is_topic(asked):
            return None                         # a view on love or a film, and then "Hope that helps", is no friend any more
        if not (general.fits(asked) if of_the_model else await self._all_worked(turn_id)):
            return None
        n = self._count[session_id] = self._count.get(session_id, -1) + 1
        # A yes is for the question, and what was said beside it does not go. With nothing that may go, nothing is offered.
        if of_the_model and n - self._offered.get(session_id, -BETWEEN_OFFERS) >= BETWEEN_OFFERS and (goes := outward.aloud(asked, yes=True)) and await self._can_search():
            self._offered[session_id], self._open[session_id] = n, goes
            return warmth.spoken("web", n)
        return warmth.spoken("close", n, self._call(session_id, name))

    def if_late(self, session_id: str, asked: str) -> tuple[float, Callable[[], Awaitable[str | None]]] | None:
        """For TextReply.sentences(): how long the answer may take, and what is said then. None with the engine's switch off: the answer is waited for as ever."""
        return (LATE_S, lambda: self.late(session_id, asked)) if style.switched_on(self._app) else None

    async def late(self, session_id: str, asked: str) -> str | None:
        """What to say while the answer does not come, or None."""
        if talk.in_danger(asked) or talk.fits(asked) or (name := await style.spoken(self._app, late=True)) is None:
            return None
        n = self._late[session_id] = self._late.get(session_id, -1) + 1
        return warmth.spoken("late", n, self._call(session_id, name))

    def _call(self, session_id: str, name: str) -> str:
        """The name, when neither this turn nor the one before it has said it. After that it rests for four turns, then eight, and so on."""
        turn, times = self._turn.get(session_id, 0), self._times.get(session_id, 0)
        if not name or times and turn - self._named[session_id] < 2 ** times:
            return ""
        self._named[session_id], self._times[session_id] = turn, times + 1
        return name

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
        """The conversation as the reply model may see it: without our sentences, or it would learn to say them itself."""
        return [m | {"content": warmth.bare(m["content"])} if m.get("role") == "assistant" else m for m in history] if history else None

    def has_pending(self, session_id: str) -> bool:
        return session_id in self._open

    def session_closed(self, session_id: str) -> None:
        for kept in self._kept():
            kept.pop(session_id, None)

    def forget(self) -> None:
        for kept in self._kept():
            kept.clear()

    def _kept(self) -> tuple[dict, ...]:
        return self._open, self._count, self._offered, self._turn, self._named, self._late, self._times


__all__ = ["SpokenCloser"]
