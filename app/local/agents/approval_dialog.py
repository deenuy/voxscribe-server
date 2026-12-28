"""A spoken yes or no to a change that waits (VOX-AGT-006 items 2 to 4 and 8, VOX-TLS-004).

    "what's waiting for me?"    the newest proposal's read-back is said. Nothing is decided
    the next turn               yes, no, a correction, or something else

A yes counts only when it answers a read-back that this conversation heard to its end, within the
window, from somebody who may decide. For a tool that asks strictly it has to be the bare word. It is
bound to the digest of the arguments that were read out, and the change then runs in its run, with a
receipt that names this turn, so this turn may say that it was made. Every other answer declines, as a
read-back in a turn always has: a no, a read-back that was cut off or went unanswered, another request.
A correction declines and asks for a new run with the person's words added; the old approval cannot
carry the new arguments.

Rules only: no model reads the answer.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local.agents import delivery, turns
from app.local.agents import records as r
from app.local.agents.port import agent_runner, version_in_force
from app.local.agents.store import AgentStore
from app.local.identity import DEVICE_CONTROL_ROLES
from app.local.voice import spoken_time as st
from app.local.voice.host import current_session
from app.local.voice.reminder_dialog import DialogReply, _heard, _norm

log = logging.getLogger("app.local.agents.approval")

ROUTE = "approval"
DONE_WITHIN_S = 5.0             # how long the turn waits for a change to be made, to say so itself
POLL_S = 0.05

NOTHING_WAITS = "Nothing is waiting for your answer."
SEVERAL = "{count} changes are waiting for your answer. This is the newest."
NOTE = "The reviewer's note on it: {note}"
STOPPED_WAITING = "I'd stopped waiting for that answer, so I left things as they were."
NOT_YOURS = "You can't decide that from here, so I left it waiting."
UNDER_WAY = "Okay, I'm doing that now. I'll have the result for you shortly."
LOOKING_AGAIN = "Okay, I left that, and I'm looking at it again."
CLOSED = {
    r.MISMATCH_CODE: "That isn't what I read to you, so I left things as they were.",
    r.USED_CODE: "That was already decided.",
    r.EXPIRED_CODE: "The time to answer that has passed, so I left things as they were.",
    r.VOID_CODE: "That tool changed in the meantime, so I left things as they were.",
}

_ASKS = re.compile(
    r"\b(?:what(?:'s| is| are)(?: still)? (?:waiting|pending)(?: for (?:me|my \w+))?|(?:is )?(?:there )?anything (?:is )?waiting"
    r"(?: for (?:me|my \w+))?|what do you need (?:me to approve|my (?:yes|approval|answer) (?:for|on))"
    r"|read (?:me )?(?:the|that|my) (?:change|changes|proposal|proposals|approval|approvals)"
    r"|what (?:should|can|do) i (?:have to )?approve)\s*[.?!]*$", re.IGNORECASE)
_CORRECTS = re.compile(r"\b(?:only|just|except|instead|but not|not the|leave out)\b", re.IGNORECASE)
_BARE_YES = frozenset({"yes", "yeah", "yep"})
_LEADING_NO = re.compile(r"^\s*(?:no|nope|nah|wait|actually)\b[\s,.!-]*", re.IGNORECASE)


@dataclass(frozen=True)
class _Read:
    """A proposal that was read out, and waits for the next turn."""

    proposal_id: str
    run_id: str
    digest: str
    line: str
    strict: bool
    at: datetime


class ApprovalDialog:
    def __init__(self, app, *, clock=None) -> None:
        self._app = app
        self._clock = clock or getattr(app.state, "clock", None) or (lambda: datetime.now(UTC))
        self._pending: dict[str, _Read] = {}

    def has_pending(self, session_id: str) -> bool:
        return session_id in self._pending

    def forget(self) -> None:
        """The device now serves somebody else: what was read out is not theirs to answer."""
        self._pending.clear()

    async def session_closed(self, session_id: str) -> None:
        if (read := self._pending.pop(session_id, None)) is not None:
            await self._decline(read, None, "session_closed")

    async def handle(self, text: str, *, session_id: str, turn_id: str | None,
                     history: Sequence[dict] | None = None, waited: timedelta | None = None) -> DialogReply | None:
        read = self._pending.pop(session_id, None)
        if read is not None:
            return await self._answer(read, text, (session_id, turn_id), history, waited)
        if _ASKS.search(text.replace("’", "'").strip()) and await turns.runs_here(self._app):
            return await self.offer(session_id)
        return None

    async def offer(self, session_id: str) -> DialogReply:
        """Read out the newest proposal that waits."""
        store = AgentStore.for_app(self._app)
        for run_id in await store.expire_proposals():
            agent_runner(self._app).notify(run_id)
        waiting = await store.proposals(state=r.WAITING)
        if not waiting:
            return DialogReply((NOTHING_WAITS,), route=ROUTE)
        p, lines = waiting[0], []
        if len(waiting) > 1:
            lines.append(SEVERAL.format(count=st.number_words(len(waiting)).capitalize()))
        if p.reviewer_note:
            lines.append(NOTE.format(note=p.reviewer_note))
        self._pending[session_id] = _Read(p.id, p.run_id, p.args_digest, p.read_back, p.confirm == "ask_strict",
                                          self._clock())
        return DialogReply((*lines, p.read_back), route=ROUTE)

    async def _answer(self, read: _Read, text: str, turn: tuple[str, str | None], history,
                      waited: timedelta | None) -> DialogReply | None:
        kind, more = st.classify_reply(text)
        late = (waited if waited is not None else self._clock() - read.at) > st.READBACK_WINDOW
        if late or not _heard(history, read.line):
            await self._decline(read, turn, "late" if late else "not_heard")
            return DialogReply((STOPPED_WAITING,), route=ROUTE) if kind in (st.ReplyKind.YES, st.ReplyKind.NO) and not more else None
        if _CORRECTS.search(text):
            return await self._correct(read, text, turn)
        if kind is st.ReplyKind.YES and (not read.strict or _norm(text) in _BARE_YES):
            return await self._approve(read, turn)
        result = await self._decline(read, turn, "no" if kind is st.ReplyKind.NO else "another_answer")
        if kind is st.ReplyKind.NO or kind is st.ReplyKind.YES:
            return DialogReply(result, answer_normally=more, route=ROUTE)
        return None                                             # answered as any other turn

    async def _approve(self, read: _Read, turn: tuple[str, str | None]) -> DialogReply:
        role = getattr(getattr(current_session(), "binding", None), "role", None)
        if role is not None and role not in DEVICE_CONTROL_ROLES:
            return DialogReply((NOT_YOURS,), route=ROUTE)
        with delivery.answered_in_turn(self._app, read.run_id):
            try:
                await AgentStore.for_app(self._app).approve(
                    read.proposal_id, args_digest=read.digest, decided_by=r.BY_TURN, turn=turn,
                    tool_version=lambda p: version_in_force(self._app, p))
            except r.NotAllowed as exc:
                agent_runner(self._app).notify(read.run_id)
                return DialogReply((CLOSED[exc.code],), route=ROUTE)
            log.info("approval: approved in a turn proposal=%s run=%s", read.proposal_id, read.run_id)
            agent_runner(self._app).notify(read.run_id)
            return DialogReply(await self._result(read.run_id) or (UNDER_WAY,), route=ROUTE)

    async def _decline(self, read: _Read, turn: tuple[str, str | None] | None, reason: str) -> tuple[str, ...]:
        """Decline, let the run end, and return what it says. Its result is then given."""
        with delivery.answered_in_turn(self._app, read.run_id):
            with contextlib.suppress(r.NotAllowed):             # decided elsewhere meanwhile
                await AgentStore.for_app(self._app).decline(read.proposal_id, decided_by=r.BY_TURN, turn=turn)
            log.info("approval: declined in a turn proposal=%s reason=%s", read.proposal_id, reason)
            agent_runner(self._app).notify(read.run_id)
            return await self._result(read.run_id) or (STOPPED_WAITING,)

    async def _correct(self, read: _Read, text: str, turn: tuple[str, str | None]) -> DialogReply:
        run = await AgentStore.for_app(self._app).run(read.run_id)
        await self._decline(read, turn, "correction")
        added = _LEADING_NO.sub("", text).strip()
        taken = await turns.hand_over(self._app, f"{run.request.rstrip(' .?!')}, {added}", session_id=turn[0], turn_id=turn[1])
        line = LOOKING_AGAIN if taken is not None and taken.run_id else (taken.line if taken else STOPPED_WAITING)
        return DialogReply((line,), route=ROUTE)

    async def _result(self, run_id: str) -> tuple[str, ...] | None:
        """What the run says when it ends in time, given here and nowhere else; None when it goes on."""
        store, until = AgentStore.for_app(self._app), time.monotonic() + DONE_WITHIN_S
        while (run := await store.run(run_id)) is not None:
            if run.state not in r.OPEN_STATES:
                given = await delivery.result(self._app, run)
                return tuple(s.text for s in given.sentences) if given.first else None
            if time.monotonic() > until:
                break
            await asyncio.sleep(POLL_S)
        return None
