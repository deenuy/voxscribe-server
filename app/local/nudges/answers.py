"""What the person answers to a nudge (VOX-AGT-025 items 7 to 9), on the card or aloud, and the samples of the settings.

    do        the one next step. What changes a record needs a yes of its own: a promise is marked as done only with `confirmed`, and never by voice
    later     it comes back, before its end
    dismiss   gone. Three in a row, and that kind comes half as often
    never     that kind is switched off

Aloud the answer counts for two minutes after the line. "Yes" to a promise or an overlap only says where it stands: nothing is changed by a word
said into a room. A sample teaches nothing and switches nothing off.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.local import tenancy
from app.local.ask.routines.dialog import ROUTE, PromptDialog
from app.local.chief_of_staff.commitments import Commitments
from app.local.nudges import detectors, travel, words
from app.local.nudges import store as s
from app.local.nudges.schedule import Keeper, changed, notice_key, on, replan
from app.local.occasions.look import LookAhead
from app.local.outbox import store as o
from app.local.voice import spoken_time as st

__all__ = ["ROUTE", "Unasked"]          # the route of an answer to what Vox began by itself, in a trace
log = logging.getLogger("app.local.nudges.answers")

ANSWER = timedelta(minutes=2)
LATER_AFTER = {s.MEETING: timedelta(minutes=5), s.LEAVE: timedelta(minutes=5), s.CONFLICT: timedelta(hours=3), s.COMMITMENT: timedelta(hours=3)}
CHAT = "chat"
SAMPLE_FOR = timedelta(minutes=15)

# These words count only as an answer: short, no question, and "never" as the answer itself. "I've never been there", "never mind", "What do I
# have later today?" and "Remind me to call Bo later" switch nothing off and are not swallowed.
_ASKS = re.compile(r"\?|^\W*(?:(?:hey|ok(?:ay)?|and|so|vox)\W+)*(?:what|when|where|who|which|why|how|is|are|am|do|does|did|can|could|will|would|should|have|has)\b", re.I)
_NEVER = re.compile(r"^\W*(?:(?:no|please|vox|ok(?:ay)?)\W+)*(?:never(?:\W+(?:again|for (?:this|these|that|those)(?: kinds?)?|(?:tell|remind|show|bring)\b.*))?\W*$"
                    r"|(?:please )?stop (?:telling|reminding|bringing)\b|don't (?:tell|remind) me (?:about )?(?:this|these|that|those)\b|no more of (?:this|these|those)\b)", re.I)
_NEVER_MIND = re.compile(r"^\W*(?:(?:no|oh|ok(?:ay)?|vox)\W+)*never ?mind\W*$", re.I)
_LATER = re.compile(r"^\W*(?:(?:no|yes|yeah|ok(?:ay)?|well|maybe|please|vox)\W+)*(?:(?:remind|tell|ask) me (?:(?:about )?(?:it|this|that) )?(?:again )?|(?:let's |i'll )?(?:do|see|look at) (?:it|this|that) )?"
                    r"(?:later|not now|another time|afterwards|in a bit|not yet|in a few minutes)(?:\W+(?:today|tonight|on|then|please|thanks|thank you|vox))*\W*$", re.I)
MOST_WORDS = 8
_HEARD = re.compile(r"^\W*(?:ok(?:ay)?|thanks|thank you|got it|all right|alright|good to know|noted|i know)\b", re.I)
_YES = {s.MEETING: "All right. What do you want to go over?", s.LEAVE: "I'll say so when it's time to go.",
        s.CONFLICT: "Both are on your Home page. I can only read your calendar, so you move one there yourself.", s.COMMITMENT: "It's on your Home page. You can mark it as done there."}
_SAID = {s.NEVER: "All right. I won't bring those up again. You can turn them back on under Personalize.", s.LATER: "All right, later.", s.DISMISS: "All right."}


class NeedsYes(Exception):
    """This answer changes a record, and the person was not asked yet."""


@dataclass(frozen=True)
class Answered:
    nudge: s.Nudge
    opens: str | None = None


def needs_yes(n: s.Nudge) -> bool:
    return n.kind == s.COMMITMENT and not n.sample


async def respond(app, n: s.Nudge, action: str, *, confirmed: bool = False) -> Answered | None:
    """None: it was answered before, or it is over."""
    store, now = s.Nudges.for_app(app), LookAhead.of(app).now()
    if action == s.DO and needs_yes(n) and not confirmed:
        raise NeedsYes
    to, opens, more = {s.DO: s.DONE, s.LATER: s.DONE, s.DISMISS: s.DISMISSED, s.NEVER: s.NEVER}[action], None, {}
    if (at := _again(n, action, now)) is not None:
        to, more = s.WAITING, {"payload": {"again": n.payload.get("again", 0) + 1, "tries": 0}, "deliver_after": at}
    elif action == s.DO and n.kind in (s.MEETING, s.CONFLICT):
        opens = CHAT
    after = await store.move(n, to, only_from=(s.DELIVERED, s.ASKING), response=action, delivered_at=n.delivered_at or now, **more)
    if after is None:
        return None
    if action == s.DO and (kept := n.payload.get("commitment")) and (promise := await Commitments.for_app(app).get(kept)) is not None and promise.active:
        await Commitments.for_app(app).close(promise)
    if not n.sample:
        if action == s.NEVER:
            await store.switch(n.kind, False)
            for other in await store.gone((n.kind,), ()):
                changed(other)
        else:
            await store.learned(n.kind, action)
    outbox = o.Outbox.for_app(app)
    if (notice := await outbox.about_key(notice_key(n))) is not None:       # its banner goes, on every device
        await outbox.receipt(notice.id, o.LIST, o.SEEN, now)
    changed(after)
    log.info("nudges: answered id=%s kind=%s action=%s", n.id, n.kind, action)
    replan(app)
    return Answered(after, opens)


def _again(n: s.Nudge, action: str, now: datetime) -> datetime | None:
    """When it is told once more: "later", and "say so when it's time to go". None when that would be too late to help."""
    if action == s.LATER:
        at = now + LATER_AFTER[n.kind]
    elif action == s.DO and n.kind == s.LEAVE and "leaveAt" in n.payload:
        at = datetime.fromisoformat(n.payload["leaveAt"])
    else:
        return None
    return at if now + timedelta(minutes=1) < at < n.expires_at else None


# ── aloud ────────────────────────────────────────────────────────────────────

def _pending(app) -> dict:
    found = getattr(app.state, "nudge_asked", None)
    if found is None:
        found = app.state.nudge_asked = {}
    return found


def worded(text: str) -> str | None:
    """never, later or dismiss, when the words are such an answer and nothing else. A plain yes or no is read by the caller."""
    if len(text.split()) > MOST_WORDS or _ASKS.search(text):
        return None
    if _NEVER_MIND.match(text):
        return s.DISMISS
    return s.NEVER if _NEVER.match(text) else s.LATER if _LATER.match(text) else None


def expect(app, n: s.Nudge, now: datetime) -> None:
    """The line goes out now: what the person says next may be the answer."""
    _pending(app)[tenancy.current_tenant()] = (n.id, now)


class Unasked:
    """What the turn router asks first (turns/router.py): are these words the answer to something that Vox began by itself, a nudge or a
    result of a routine? None when they are not, and the turn goes on."""

    def __init__(self, app) -> None:
        self._app, self._routine = app, PromptDialog(app)

    def _waits(self) -> str | None:
        asked = _pending(self._app).get(tenancy.current_tenant())
        return asked[0] if asked is not None and LookAhead.of(self._app).now() - asked[1] <= ANSWER else None

    def has_pending(self, session_id: str) -> bool:
        return self._waits() is not None or self._routine.has_pending(session_id)

    def forget(self) -> None:
        _pending(self._app).clear()
        self._routine.forget()

    async def answered(self, text: str) -> list[str] | None:
        if (nudge_id := self._waits()) is not None:
            _pending(self._app).pop(tenancy.current_tenant(), None)
            if (said := await self._to_nudge(nudge_id, text)) is not None:
                return said
        return await self._routine.answered(text)

    async def _to_nudge(self, nudge_id: str, text: str) -> list[str] | None:
        kind, more = st.classify_reply(text)
        if (meant := worded(text)) is not None:
            action, said = meant, _SAID[meant]
        elif kind is st.ReplyKind.NO and not more:
            action, said = s.DISMISS, "All right."
        elif kind is st.ReplyKind.YES and not more:
            action, said = s.DO, ""
        elif _HEARD.match(text) and len(text.split()) <= 4:
            return ["All right."]           # heard, and nothing asked for: no dismissal
        else:
            return None
        n = await s.Nudges.for_app(self._app).get(nudge_id)
        if n is None or not on(self._app):
            return None
        try:
            done = await respond(self._app, n, action)
        except NeedsYes:
            done = None
        if n.sample and action == s.NEVER:
            said = "All right. That was a sample, so nothing is switched off."
        return [said or _YES[n.kind] if done is not None or action == s.DO else "All right."]


# ── a sample ─────────────────────────────────────────────────────────────────

async def sample(app, kind: str) -> s.Nudge:
    """One with invented facts, told now, the way the real ones are told. It asks no gate, since the person asked for it, and Google nothing."""
    look = LookAhead.of(app)
    now, tz = look.now(), look.zone()
    starts, key, more = (now + timedelta(minutes=10)).replace(second=0, microsecond=0), f"sample:{kind}:{uuid.uuid4()}", {}
    if kind == s.MEETING:
        shown, said = words.meeting("Sample meeting", starts, now, tz, words.until(starts + timedelta(minutes=30), None, tz), "")
    elif kind == s.LEAVE:
        leave, starts = starts, starts + timedelta(minutes=20)
        shown, said = words.leave("Sample visit", starts, leave, now, tz, None)
        more = {"title": "Sample visit", "leaveAt": leave.astimezone(UTC).isoformat()}
        travel.hold(app, key, travel.Drive(15, None, now))
    elif kind == s.CONFLICT:
        starts += timedelta(hours=2)
        shown, said = words.conflict(("Sample meeting", starts), ("Sample call", starts + timedelta(minutes=30)), now, tz)
    else:
        today = now.astimezone(tz).date()
        shown, said = words.commitment("Send the sample page", today, today)
    c = s.Candidate(kind, key, detectors.LOW, now, now + SAMPLE_FOR, {**more, "reason": "You asked for a sample. Its facts are invented.", "evidence": [], "message": f"{words.SAMPLE} {shown}",
                                                                      "spoken": said, "aboutAt": starts.astimezone(UTC).isoformat()})
    store = s.Nudges.for_app(app)
    n = await store.add(c, s.WAITING, sample=True)
    await Keeper(app).tell(n, now)
    replan(app)
    log.info("nudges: sample id=%s kind=%s", n.id, kind)
    return await store.get(n.id) or n
