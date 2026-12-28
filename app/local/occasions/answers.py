"""The short talk after "Are you prepared?" (VOX-JDG-004). Rules only.

    the person says                 Vox
    yes, I'm ready                  "Good luck."
    no                              "Shall I put together what I have?", once
    help me prepare                 what the records have (prepare.py), at most three things aloud
    remind me in 20 minutes         does it, with no second question. After the start: says so and offers the latest time
                                    that helps
    not today, stop                 nothing more about this entry

By voice the answer comes with the wake phrase, within two minutes. Then it belongs to the question; anything else, and
anything later, is a turn like any other. In the app the same answers are buttons until the entry begins. What was
answered is the state of the occasion and not a fact about the person.
"""
from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta

from app.local.occasions import rules
from app.local.occasions import store as s
from app.local.occasions.look import LookAhead
from app.local.occasions.prepare import Preparation, prepare
from app.local.outbox import store as o
from app.local.tools import builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext, ToolResult
from app.local.voice import spoken_time as st
from app.local.voice.adapters.gate_policy import passes
from app.local.voice.reminder_dialog import DialogReply
from app.local.voice.reminder_store import device_zone

log = logging.getLogger("app.local.occasions.answers")

ROUTE = "occasion"
WITHIN = timedelta(minutes=2)               # an answer by voice belongs to the question this long
HELPS = timedelta(minutes=10)               # the latest reminder that still helps, before the start
ASKED, OFFERED, OFFERED_TIME = "asked", "offered", "offered_time"

GOOD_LUCK = "Good luck."
OFFER = "Shall I put together what I have?"
CLOSED = "Okay. I won't bring it up again."
OKAY = "Okay."
AT = "I'll remind you at {clock}."
TOO_LATE = "That's after it begins."
TOO_LATE_OFFER = "That's after it begins. I can remind you at {clock}. Shall I?"
SUBJECT = "your interview"

_READY = re.compile(r"^(?:(?:yes|yeah|yep|sure)[, ]+)?(?:i'?m|i am|we're|all)?\s*(?:ready|prepared|set|good)(?: to go)?$")
_NOT_READY = re.compile(r"^(?:(?:no|nope)[, ]+)?(?:not yet|not really|not at all|i'?m not(?: (?:ready|prepared))?|i am not(?: (?:ready|prepared))?)$")
_HELP = re.compile(r"\bhelp me (?:to )?(?:prepare|get ready|prep)\b|^(?:please )?prepare me\b|^(?:let's|lets) prepare$")
_NOT_TODAY = re.compile(r"^(?:no[, ]+)?(?:not today|stop|stop it|leave it|never mind|nevermind|skip it|don'?t ask(?: me)?(?: again)?)$")
_REMIND = re.compile(r"\bremind me\b", re.IGNORECASE)
_WAKE = re.compile(r"^(?:(?:hey|hi|okay|ok|oh) )?(?:vox|box|fox)\b[, ]*")

READY, NOT_READY, HELP, NOT_TODAY, LATER = "ready", "not_ready", "help", "not_today", "later"


def answer_in(text: str) -> str | None:
    """Which of the answers the words are, or None. "Remind me ..." with something of its own to be reminded of is not one."""
    plain = _WAKE.sub("", re.sub(r"\s+", " ", text.replace("’", "'").lower()).strip(" .!?,"))
    if _HELP.search(plain):
        return HELP
    if _NOT_TODAY.match(plain):
        return NOT_TODAY
    if _REMIND.search(plain):
        return LATER
    if _READY.match(plain):
        return READY
    if _NOT_READY.match(plain):
        return NOT_READY
    kind, more = st.classify_reply(plain)
    if more:
        return None
    return {st.ReplyKind.YES: READY, st.ReplyKind.NO: NOT_READY}.get(kind)


class Talk:
    """What an answer does, for the voice and for the app alike."""

    def __init__(self, app) -> None:
        self._app, self._look, self._store = app, LookAhead.of(app), s.OccasionStore.for_app(app)

    async def open(self) -> s.Occasion | None:
        """The occasion whose question was put within the last two minutes."""
        now = self._look.now()
        asked = [x for x in await self._store.in_state(s.TOLD)
                 if x.step is not None and x.step_at is not None and now - x.step_at <= WITHIN and x.starts_at > now]
        return max(asked, key=lambda x: x.step_at) if asked else None

    async def _step(self, x: s.Occasion, step: str | None, *, state: str = s.TOLD, **more) -> s.Occasion:
        now = self._look.now()
        after = await self._store.change(x, now, state=state, step=step, step_at=now if step else None, **more)
        notice = await o.Outbox.for_app(self._app).about_key(x.key)
        if notice is not None:                      # answered is seen: its banner goes
            await o.Outbox.for_app(self._app).receipt(notice.id, o.LIST, o.SEEN, now)
        return after

    async def ready(self, x: s.Occasion) -> list[str]:
        await self._step(x, None, state=s.CLOSED)
        return [GOOD_LUCK]

    async def not_ready(self, x: s.Occasion) -> list[str]:
        await self._step(x, OFFERED)
        return [OFFER]

    async def not_today(self, x: s.Occasion) -> list[str]:
        await self._step(x, None, state=s.CLOSED, tell=False, again_at=None)
        return [CLOSED]

    async def leave(self, x: s.Occasion) -> list[str]:
        await self._step(x, None)
        return [OKAY]

    async def prepared(self, x: s.Occasion) -> Preparation:
        title = self._look.title_of(x)
        if title is None:
            await self._look.fresh(within=timedelta(0))         # the engine started again since: the title was only in memory
            title = self._look.title_of(x)
        return await prepare(self._app, x, title if title and passes(self._app, title) else None, self._look.zone())

    async def help(self, x: s.Occasion) -> list[str]:
        made = await self.prepared(x)
        await self._step(x, None)
        return made.aloud()

    def latest(self, x: s.Occasion) -> datetime | None:
        at = x.starts_at - HELPS
        return at if at > self._look.now() else None

    async def later(self, x: s.Occasion, at: datetime) -> None:
        await self._step(x, None, again_at=at)
        self._look.wake()


class OccasionDialog:
    """One for each voice session's router (turns/router.py)."""

    def __init__(self, app) -> None:
        self._app = app
        self._asked: set[str] = set()               # sessions in which Vox's last words here were a question

    def has_pending(self, session_id: str) -> bool:
        return session_id in self._asked

    def session_closed(self, session_id: str) -> None:
        self._asked.discard(session_id)

    def forget(self) -> None:
        self._asked.clear()

    async def handle(self, text: str, *, session_id: str, turn_id: str | None) -> DialogReply | None:
        self._asked.discard(session_id)
        answer = answer_in(text)
        if answer is None or product_mode(self._app) != "personal":
            return None
        talk = Talk(self._app)
        x = await _question(talk)
        if x is None:
            return None
        said = await self._said(talk, x, answer, text, CallContext(session_id, turn_id, confirm_turn_id=turn_id))
        if said is None:
            return None
        if said[-1].endswith("?"):
            self._asked.add(session_id)
        log.info("occasions: answer=%s step=%s id=%s", answer, x.step, x.id)
        return DialogReply(tuple(said), route=ROUTE)

    async def _said(self, talk: Talk, x: s.Occasion, answer: str, text: str, ctx: CallContext) -> list[str] | None:
        if answer == HELP or answer == READY and x.step == OFFERED:
            return await talk.help(x)
        if answer == NOT_TODAY:
            return await talk.not_today(x)
        if answer == LATER:
            return await self._remind(talk, x, text, ctx)
        if answer == READY and x.step == OFFERED_TIME:
            at = talk.latest(x)
            return await self._set(talk, x, at, ctx) if at is not None else [TOO_LATE]
        if answer == READY:
            return await talk.ready(x)
        return await talk.leave(x) if x.step in (OFFERED, OFFERED_TIME) else await talk.not_ready(x)

    async def _remind(self, talk: Talk, x: s.Occasion, text: str, ctx: CallContext) -> list[str] | None:
        look = LookAhead.of(self._app)
        parsed = st.parse_when(text, now=look.now(), tz=look.zone())
        if not parsed.ok or parsed.value.alternatives or st.reminder_subject(parsed.remainder).text:
            return None                             # a reminder about something else, or its dialog has a question
        at = parsed.value.instant.astimezone(UTC)
        if at < x.starts_at:
            return await self._set(talk, x, at, ctx)
        latest = talk.latest(x)
        await talk._step(x, OFFERED_TIME if latest else None)
        return [TOO_LATE_OFFER.format(clock=st.say_clock(latest, tz=look.zone()))] if latest else [TOO_LATE]

    async def _set(self, talk: Talk, x: s.Occasion, at: datetime, ctx: CallContext) -> list[str]:
        """Through the tool runtime, so that "I'll remind you" has its receipt. What is written is the occasion and not a
        reminder of its own: it moves with the entry, and it is gone when the entry is."""
        look = LookAhead.of(self._app)

        async def write(_args: dict) -> ToolResult:
            await talk.later(x, at)
            return ToolResult(fields={"reminder_id": x.id}, ref=x.id)

        clock = st.say_clock(at, tz=look.zone())
        out = await tool_runtime.call(
            self._app, builtin.REMINDER_CREATE,
            {"text": SUBJECT, "fire_at": at.isoformat(), "when": clock.capitalize(),
             "time_zone": device_zone(getattr(self._app.state, "settings", None))}, ctx, write)
        return [AT.format(clock=clock)] if out.executed else [out.line]


async def _question(talk: Talk) -> s.Occasion | None:
    """The open question. This is asked before every "yes" and "no" of a conversation, so its trouble never costs a turn."""
    try:
        return await talk.open()
    except Exception as exc:  # noqa: BLE001 - the words are then a turn like any other
        log.warning("occasions: the open question was not read error=%s", type(exc).__name__)
        return None


async def stopped(app, text: str) -> None:
    """A closing phrase ends the conversation before any dialog is asked. "Stop" right after the question also means the
    entry."""
    if answer_in(text) == NOT_TODAY and product_mode(app) == "personal":
        talk = Talk(app)
        if (x := await _question(talk)) is not None:
            await talk.not_today(x)


def is_question(x: s.Occasion, now: datetime) -> bool:
    """Whether the app shows the answers beside it."""
    return x.state == s.TOLD and x.kind == rules.INTERVIEW and x.sure == rules.CERTAIN and x.again_at is None and x.starts_at > now
