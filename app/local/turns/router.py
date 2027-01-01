"""Which route answers the words of a turn: rules first, then the reply model.

Shared by the voice host (through voice/adapters/delegate_ollama.py) and by a voice client
elsewhere (client_sessions.py). One router per device or client session: it holds the background
tasks that session started and its reminder dialog.

Routing, in order, all before the reply model is called (T14/T16):

  reminder reminders and timers (voice/reminder_dialog.py, PL45): "remind me ..." is read back
           and set only on the next turn's yes; "set a timer for ..." starts at once; lists,
           the time left and cancelling. A turn that answers a read-back is the dialog's too.
           Every step goes through the tool runtime and leaves its audit row
  apple    adding to this Mac's calendars or Apple Reminders (voice/apple_dialog.py, PL88), in the
           same way: "add dentist to my calendar on Friday at three". Asked before the reminder
           dialog, unless that one waits for an answer
  occasion an answer to "you have an interview in one hour. Are you prepared?", within two minutes of it
           (occasions/answers.py): yes, no, help me prepare, remind me in twenty minutes, not today
  watch    "watch the news for ..." is read back and starts on the next turn's yes; "stop watching ..."; and "what
           are you watching for me?", "what have you been doing?", told from stored rows (responsibilities/).
           The reply model is never asked what Vox does by itself
  approval "what's waiting for me?" reads out the change a run proposes, and the next turn's yes or no
           decides it (agents/approval_dialog.py)
  rerun    a yes to last turn's stale-result offer submits the same request again
  cancel   "cancel that", "never mind": the newest open task is cancelled, "Okay, cancelled."
  change   "actually, X", "search for X instead": the newest open task is cancelled and X
           is submitted in its place
  results  "what did you find?": the waiting results, or that the task is still running
  clock    the pre-router's answer from the OS clock, one sentence, no model and no tool
  local    a question one fast tool answers in the turn (local_tools.py): the calculator,
           "what's on my calendar today"
  thinker  a delegation signal or a pre-router search route: the request is submitted to the
           lane and the talker says it is looking it up. When the network decision refuses
           web search (senior care, classroom, the profile, privacy offline: PL41) nothing is
           submitted, one `refused` tool row is written and the scripted refusal is spoken.
           In the personal product with runs turned on the request becomes a run, and so do words a
           rule knows as one: several sums in a row, a search of the person's library
  tools    a question a rule gives to one tool: the weather, from its graph (tool_graphs/), which may ask for a
           missing detail; the brief, a sum and the others in one call (local_tools.py)
  recall   "what do you remember about me", "what did I tell you about the dentist", "when is my pottery
           class": answered from what the person asked to have remembered, and "no, it's Tuesday now"
           after it (memory_store/recall.py). Asked after the dialogs above. Personal only
  talker  the reply model, which has no tools, given the few remembered items that bear on the turn.
           If it emits [DELEGATE: <request>] for something that changes from day to day the request
           goes to the lane. The marker is never spoken, and a reply with nothing to say is asked for
           once more

The session's expressiveness (voice/expression.py, PL66) chooses the talker's prompt. In
natural the talker's own sentences, and the thinker's summary, go through the register's
deterministic rules before the gate; scripted lines (refusals, read-backs, confirmations, the
lane's phrases) never do. In natural the reply has no immediate thinking cue: the host says one
only when the reply is late (PL67).

The lane is polled at the start of every turn: a finished result is spoken after the turn's own
reply, through the same gate; a stale one is offered instead of read out. Nothing here runs on
another thread, and the thinker is an asyncio task on the session's event loop.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from voxscribe.session.ports import ReplyStream

from app.local import assembled, cards, reply_chain
from app.local.agents import rules
from app.local.agents import turns as runs
from app.local.agents.approval_dialog import ApprovalDialog
from app.local.agents.library import recent
from app.local.ask.routines import dialog as routine_prompt
from app.local.feeds import movies
from app.local.memory_store import recall
from app.local.observability import trace as traces
from app.local.occasions.answers import OccasionDialog
from app.local.places import where
from app.local.responsibilities.dialog import ROUTE as WATCH
from app.local.responsibilities.dialog import WatchDialog
from app.local.tool_graphs import added as added_graph
from app.local.tool_graphs.desk import Found, ToolDesk
from app.local.tools.builtin import APPLE_EVENTS, MEMORY_RECALL, WEB_SEARCH
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext
from app.local.turns import about as page_of
from app.local.turns import background, bridge, closer, goes_out, live, local_tools, map_page, one
from app.local.voice import delegate_lane as dl
from app.local.voice import expression, opening, remind_me, spare
from app.local.voice import reminder_store as rs
from app.local.voice.adapters.events_app import publish as publish_event
from app.local.voice.adapters.gate_policy import session_policy
from app.local.voice.adapters.store_postgres import PostgresDelegateTaskStore
from app.local.voice.apple_dialog import ROUTE as CALENDAR
from app.local.voice.apple_dialog import AppleDialog, reminded_of
from app.local.voice.calendar_rest import CalendarRest
from app.local.voice.delegate_lane import DelegateLane, DelegateTask, IntentKind
from app.local.voice.host import current_session
from app.local.voice.reminder_dialog import DialogReply, ReminderDialog
from app.local.voice.things_dialog import ThingsDialog

log = logging.getLogger("app.local.voice.delegate")

TASK_EVENT = "wake.delegate"     # status only: a result reaches a person through the gate

# A second question to a reply model that gave nothing is only worth its wait soon after the first.
ASK_AGAIN_WITHIN_S = 5.0

# Hands a request to the background. Returns None when it was taken, or the scripted refusal line
# when it may not run (PL41): then nothing is submitted.
Submit = Callable[[str], Awaitable[str | None]]


def session_persona():
    """The session's assistant settings (name, persona label, system prompt), read once when it
    opened; None outside a session. The thinker's task inherits the session it was started in."""
    session = current_session()
    return session.settings if session is not None else None


def session_register() -> str:
    """The session's register; plain outside a session."""
    session = current_session()
    return getattr(session, "expressiveness", expression.PLAIN) if session is not None else expression.PLAIN


def _natural() -> bool:
    return session_register() == expression.NATURAL


def _cue(text: str) -> str | None:
    """The thinking cue said at once before a reply: plain only (in natural the host says one
    only when the reply is late)."""
    return reply_chain.THINKING_PHRASE if text and not _natural() else None


async def _shaped(sentences: AsyncIterator[str], *, reaction_allowed: bool = True,
                  shape: expression.ReplyShape | None = None) -> AsyncIterator[str]:
    """The reply model's sentences under the natural register's rules, and the opener kept for
    the session's next reply. Names of what was removed are logged, never words."""
    session = current_session()
    shape = shape or expression.ReplyShape()
    previous = getattr(session, "last_opener", None) if session is not None else None
    async for sentence in expression.shape_reply(sentences, previous_opener=previous,
                                                 shape=shape,
                                                 reaction_allowed=reaction_allowed):
        yield sentence
    if reaction_allowed and session is not None:
        session.last_opener = shape.opener
    if shape.reaction or shape.removed:
        log.info("voice delegate: register reaction=%s removed=%s", shape.reaction or "none",
                 ",".join(shape.removed or ()) or "none")


def _waited() -> timedelta | None:
    """The silence the host measured between the end of the last reply and the start of this
    turn's speech; None when it does not know."""
    session = current_session()
    ended, onset = getattr(session, "reply_ended_mono", None), getattr(session, "speech_onset_mono", None)
    return None if ended is None or onset is None else timedelta(seconds=max(0.0, onset - ended))


class TurnRouter:
    """`_think` is the background worker, given by the adapter that extends this class."""

    def __init__(self, app, *, lane: DelegateLane | None = None,
                 reminder_store=None, clock=None, reminder_gate=None) -> None:
        self._app = app
        self._task_store = PostgresDelegateTaskStore(app)
        self.lane = lane or DelegateLane(runner=self._think, on_change=self._task_changed, timeout_s=one.lane_s(app, dl.THINKER_TIMEOUT_S))
        self._contexts: dict[str, list[dict]] = {}      # task id -> history when submitted
        self._shown: dict[str, list[cards.Card]] = {}   # task id -> its result for a screen, until it is delivered
        self._offered: DelegateTask | None = None       # stale result offered last turn
        self._bridged: tuple[bridge.Slot, str] | None = None    # the question asked while a lookup ran, and that lookup (turns/bridge.py)
        self._plain = False                             # "just tell me": no such question in this session any more
        self._writes: set[asyncio.Task] = set()
        self.handed: background.Handover | None = None  # what the last turn handed over, if any
        self._reminder_store = (reminder_store if reminder_store is not None
                                else rs.ReminderStore.for_voice(app))
        self.reminders = ReminderDialog(app, self._reminder_store, clock=clock,
                                        gate=reminder_gate)
        self.apple = AppleDialog(app, clock=clock, gate=reminder_gate)
        self.rest = CalendarRest()
        self.closer = closer.SpokenCloser(app)
        self._cut = False               # the model's answer was stopped at the length of a spoken reply
        self.only_talk: tuple[str | None, bool | None] = (None, None)      # (turn, whether it did nothing but answer): turns/taken_back.py
        self.things = ThingsDialog(app, clock=clock, gate=reminder_gate)
        self.approvals = ApprovalDialog(app, clock=clock)
        self.occasion = OccasionDialog(app)
        self.watch = WatchDialog.of(app)
        self.routine = routine_prompt.PromptDialog(app)
        self.recall = recall.RecallDialog(app)
        self.tools = ToolDesk(app)

    @property
    def _settings(self):
        return getattr(self._app.state, "settings", None)

    @property
    def model(self) -> str:
        return reply_chain.reply_settings(self._settings)[0]

    def _begun(self, session_id: str | None) -> str:
        """The line that says a lookup has begun. With one Vox it is said in other words each time (turns/one.py)."""
        return one.begun(self._app, session_id) if assembled.on(self._app) else dl.DELEGATING_PHRASE

    async def reply(self, turn_text: str, session_id: str, *, turn_id: str | None = None,
                    history: Sequence[dict] | None = None, speculation=None,
                    system_note: str | None = None,
                    system_prefix: str | None = None, screen: bool = False, about: str | None = None) -> ReplyStream:
        """The answer, given only while nothing was forgotten since it was begun (turns/live.py)."""
        return await live.answer(self._app, self, turn_text, session_id, turn_id=turn_id, history=history, speculation=speculation,
                                 more={"system_note": system_note, "system_prefix": system_prefix, "screen": screen, "about": about})

    async def route_reply(self, turn_text: str, session_id: str, *, turn_id: str | None, history: Sequence[dict] | None, speculation,
                          system_note: str | None, system_prefix: str | None, screen: bool, about: str | None) -> ReplyStream:
        """`screen`: the answer is read there and not heard, so a long one is given whole.
        `about`: the tool whose page the words were typed on (turns/about.py). Nothing else answers them."""
        text = turn_text.strip()
        hist = await one.history(self._app, session_id, self.closer.without(history))
        beside = one.beside(self._app, session_id)
        if speculation is not None and getattr(speculation, "beside", beside) != beside:
            speculation.cancel()                # it was begun without what they typed a moment ago
            speculation = None
        self.handed, self._cut, self.only_talk = None, False, (turn_id, None)
        asked_before = any(d.has_pending(session_id) for d in self._asking)     # these words decide on something that was read back
        trace, started = traces.current(), traces.now_ms()

        if (wanted := self.closer.answered(session_id, text, _waited())) is not None:      # a yes or a no to what the last answer ended with
            _stop(speculation)
            line = (await self._submitter(wanted, session_id, turn_id, hist)(wanted) or self._begun(session_id)) if wanted else closer.ENDED_LINE
            route = "delegate" if wanted else closer.ROUTE
            if trace is not None:
                trace.routed(route, since_ms=started)
            own = self._with_delivery(_each([line]), bool(wanted), screen=screen)
            return ReplyStream(sentences=self._closed(own, session_id, turn_id, wanted, route, screen), source=route, cue=_cue(text), fallback=reply_chain.FALLBACK_PHRASE)

        if (rest := self.rest.answered(session_id, text, _waited())) is not None:
            _stop(speculation)
            if trace is not None:
                trace.routed(CALENDAR, since_ms=started)
            return ReplyStream(sentences=_each(rest), source=CALENDAR, cue=_cue(text), fallback=reply_chain.FALLBACK_PHRASE)
        text = one.with_place(self.rest.whole(session_id, text), hist)
        if (told := await self.routine.answered(text)) is not None:        # yes, "read them" or "later" to "want to look?" (ask/routines/prompt.py)
            getattr(speculation, "cancel", lambda: None)()
            if trace is not None:
                trace.routed(routine_prompt.ROUTE, since_ms=started)
            return ReplyStream(sentences=_each(told), source=routine_prompt.ROUTE, cue=_cue(text), fallback=reply_chain.FALLBACK_PHRASE)

        if not any(d.has_pending(session_id) for d in (*self._asking, self.watch)):
            said = await self.occasion.handle(text, session_id=session_id, turn_id=turn_id)
            if said is not None:
                _stop(speculation)
                if trace is not None:
                    trace.routed(said.route, since_ms=started)
                return ReplyStream(sentences=_each(said.sentences), source=said.route, cue=_cue(text), fallback=reply_chain.FALLBACK_PHRASE)

        if about is None and not self.awaiting_answer(session_id) and (found := await where.told(self._app, text, session_id, aloud=True)) is not None:       # the way somewhere, a saved place
            _stop(speculation)
            return ReplyStream(sentences=_each([where.spoken(found)]), source=where.ROUTE, cue=_cue(text), fallback=reply_chain.FALLBACK_PHRASE)

        # A watch is taken here, before a search or a reminder can have its words, and what Vox does by itself is told
        # from rows and never by the reply model, which made it up (VOX-WCH-001, 007).
        if about in (None, "news_watch") and not any(d.has_pending(session_id) for d in (*self._asking, self.occasion)):
            busy = [task.request for task in self.lane.active()]
            if (told := await self.watch.handle(text, session_id=session_id, turn_id=turn_id, busy_with=busy)) is not None:
                _stop(speculation)
                if trace is not None:
                    trace.routed(WATCH, since_ms=started)
                return ReplyStream(sentences=_each(told) if isinstance(told, list) else told, source=WATCH, cue=_cue(text), fallback=reply_chain.FALLBACK_PHRASE)

        # "Remind me what's on tomorrow" wants to be told; "add a reminder" is a task (voice/remind_me.py).
        # The person's own assistant only: elsewhere "remind me about my pills" keeps asking for the time.
        # What asks for the calendar needs no other words: a local tool takes it as it was said.
        if (product_mode(self._app) == "personal" and not self.awaiting_answer(session_id) and not reminded_of(text)
                and (asked := remind_me.told(text)) is not None):
            text = asked
            speculation = _stop(speculation)    # it was asked with the words before

        if about is not None:
            sentences, source = await self._only(about, text, session_id, turn_id, hist, system_prefix, screen=screen)
            if trace is not None:
                trace.routed(source, since_ms=started)
            log.info("voice delegate: route=%s about=page session_id=%s", source, session_id)
            own = _each(sentences) if isinstance(sentences, list) else sentences
            return ReplyStream(sentences=self._with_delivery(own, True, screen=screen, only_asked=True), source=source,
                               cue=None, fallback=reply_chain.FALLBACK_PHRASE)

        # Reminders, timers and new calendar entries: deterministic, no model, every step through the
        # tool runtime (PL45, PL88). The read-back is spoken on one turn and acted on at the next.
        # A local tool that goes first takes its words before them, unless one waits for an answer.
        handled, here = None, False
        if self.awaiting_answer(session_id) or not local_tools.goes_first(self._app, text):
            handled = await self._ask_dialogs(text, session_id, turn_id, hist)
        prefix: list[str] = list(handled.sentences) if handled is not None else []
        if handled is not None:
            log.info("voice delegate: route=%s answer_normally=%s session_id=%s",
                     handled.route, handled.answer_normally, session_id)
            if not handled.answer_normally:
                if trace is not None:
                    trace.routed(handled.route, since_ms=started)
                _stop(speculation)
                return ReplyStream(
                    sentences=_each(prefix),
                    source=handled.route,
                    cue=_cue(text),
                    fallback=reply_chain.FALLBACK_PHRASE,
                )

        elif not (here := one.said_here(self._app, text, hist)) and (known := await self.recall.handle(text, session_id=session_id, turn_id=turn_id, history=hist,
                                                facts=system_prefix)) is not None:
            _stop(speculation)
            log.info("voice delegate: route=%s session_id=%s", recall.ROUTE, session_id)
            return ReplyStream(sentences=_each(known), source=recall.ROUTE, cue=_cue(text),
                               fallback=reply_chain.FALLBACK_PHRASE)

        submit = self._submitter(text, session_id, turn_id, hist)

        offered, self._offered = self._offered, None
        begins: asyncio.Future[str] | None = None       # the first clause, for whoever says the answer (voice/opening.py)
        fixed, source, deliver = (None, "llm", True) if here else await self._route(
            text, offered, submit, CallContext(session_id=session_id, turn_id=turn_id), screen=screen)
        self.only_talk = (turn_id, not asked_before and handled is None and (fixed is None or source in ("clock", "calculator", "weather")))
        if fixed is None:
            remembered = await recall.for_reply(self._app, text, turn_id)
            one.prompted(self._app, turn_id)
            persona, system_note, speculation = one.fitted(self._app, session_persona(), text, system_note or (one.from_here(text, hist) if here else None), speculation, remembered, system_prefix)
            if speculation is None and (folded := one.folded(self._app, hist)):
                system_prefix = f"{system_prefix}\n\n{folded}" if system_prefix else folded

            if not screen and not prefix and getattr(self._settings, "early_clause", False) and opening.allowed(session_policy(self._app), text):
                begins = asyncio.get_running_loop().create_future()

            def ask(*, helper: bool) -> reply_chain.ReplySource:
                return reply_chain.talker_sentences(
                    self._app, session_id, text, history=hist,
                    pre_stream=speculation if helper else None, system_note=system_note,
                    system_prefix=system_prefix, persona=persona,
                    expressiveness=session_register(), helper=helper, remembered=remembered,
                    opening=begins if helper else None)

            first = ask(helper=True)
            own, source = self._talk(text, first, lambda: ask(helper=False), submit, session_id, knows=bool(hist or remembered or system_prefix) or assembled.on(self._app)), first.source
        else:
            _stop(speculation)
            own = _each(fixed) if isinstance(fixed, list) else fixed
        if trace is not None:
            trace.routed("llm" if source == "pre_stream" else source, since_ms=started)
        log.info("voice delegate: route=%s session_id=%s", source, session_id)
        said = self._with_delivery(_prepend_then(prefix, self._or_down(own, lambda: stream)), deliver, screen=screen)
        stream = ReplyStream(sentences=self._closed(said, session_id, turn_id, text, source, screen),
                             source=source,
                             cue=_cue(text),
                             fallback=reply_chain.FALLBACK_PHRASE)
        stream.opening = begins
        return stream

    async def _closed(self, own: AsyncIterator[str], session_id: str, turn_id: str | None, asked: str, source: str, screen: bool) -> AsyncIterator[str]:
        """The answer, and then its warm close when one suits it (turns/closer.py). Nothing is looked up for it before the answer has been given."""
        said = []
        async for sentence in one.suited(self._app, own, source):
            said.append(sentence)
            yield sentence
        handed = self.handed                    # work that still goes on, or that failed, has no close
        unfinished = handed is not None and (handed.task is None or handed.task.error is not None or handed.task.status in dl.ACTIVE_STATUSES)
        if not said or screen or self._cut or unfinished or self._offered is not None or self.awaiting_answer(session_id):
            return
        if (line := await self.closer.line(session_id, turn_id, asked, source, " ".join(said))) is not None:
            log.info("voice delegate: closer=%s session_id=%s", "offer" if self.closer.has_pending(session_id) else "close", session_id)
            yield line

    async def _or_down(self, sentences: AsyncIterator[str], stream: Callable[[], ReplyStream]) -> AsyncIterator[str]:
        """With no reply model there is no point in asking the person to say it again: the line for a reply that holds
        nothing says what still works instead (VOX-RPL-008). Elsewhere than in the personal product the reply fails closed."""
        try:
            async for sentence in sentences:
                yield sentence
        except spare.ModelDown:
            if product_mode(self._app) != "personal":
                raise
            stream().fallback = spare.DOWN_LINE

    def is_for_model(self, text: str) -> bool:
        """Whether the reply model would probably answer these words, asked without acting on any of them. It decides
        only what is worth starting early: the turn itself is routed as always."""
        return (spare.may_ask(self.model) and dl.detect_intent(text) is None and one.outright(self._app, text) is None
                and not one.looks_up(self._app, text, reply_chain.route_turn(self._settings, text)) and not runs.asks_for_run(text)
                and local_tools.find(self._app, text) is None and not (movies.on(self._app) and movies.asks(text, movies.today_of(self._app)))
                and all(record(text) is None for record in page_of.RECORDS.values())
                and (product_mode(self._app) != "personal" or remind_me.told(text) is None))

    def _submitter(self, said: str, session_id: str, turn_id: str | None, hist: list[dict] | None,
                   about: str | None = None) -> Submit:
        async def submit(request: str) -> str | None:
            self.only_talk = (turn_id, False)
            self.handed = handed = await background.hand_over(
                self._app, self.lane, request, said=said, session_id=session_id, turn_id=turn_id, about=about)
            if handed.refusal is not None:
                log.info("voice delegate: background work refused session_id=%s", session_id)
                return handed.refusal
            if hist and handed.task is not None and handed.task.status in dl.ACTIVE_STATUSES:
                self._contexts[handed.task.task_id] = hist
            return None
        return submit

    async def _only(self, about: str, text: str, session_id: str, turn_id: str | None, hist: list[dict] | None,
                    facts: str | None, *, screen: bool) -> tuple[list[str] | AsyncIterator[str], str]:
        """The answer of one tool, by its own rules, and the route: (sentences, source). A read-back that waits is
        answered first, by the dialog that asked. Whatever the tool cannot answer goes nowhere else."""
        ctx, owns = CallContext(session_id=session_id, turn_id=turn_id), page_of.owns(about)
        dialogs = {"things": self.things, "apple": self.apple, "reminders": self.reminders}
        waiting = next((name for name, dialog in dialogs.items() if dialog.has_pending(session_id)), None)
        before: list[str] = []
        for said in page_of.wordings(about, text):
            for name, dialog in dialogs.items():
                record = page_of.RECORDS[name](said)
                if name != waiting and (record is None or not owns(record)):
                    continue
                out = await dialog.handle(said, session_id=session_id, turn_id=turn_id, history=hist, waited=_waited())
                waiting = None if name == waiting else waiting
                before += out.sentences if out is not None else ()
                if out is not None and not out.answer_normally:
                    return before, out.route
            if (found := local_tools.find(self._app, said, owns)) is not None:
                tool, args = found
                return [*before, *await local_tools.answer(self._app, tool, args, ctx, said)], tool.route
            if (graph := self.tools.find_only(said, session_id, owns)) is not None:
                return [*before, *await self.tools.answer(graph, said, ctx)], graph.graph.route
        if owns(MEMORY_RECALL) and (known := await self.recall.handle(text, session_id=session_id, turn_id=turn_id, history=hist,
                                                                      facts=facts)) is not None:
            return [x async for x in one.given(known)], recall.ROUTE
        if (added := await page_of.connector(self._app, about)) is not None and product_mode(self._app) == "personal":
            found = Found(added_graph.GRAPH, added_graph.match(text, [added]) or {"connector": added, "words": text})
            return self._first_then(found, text, ctx), added_graph.GRAPH.route
        if about == "google_maps":
            return await map_page.answer(self._app, text, session_id) or page_of.cannot(about), where.ROUTE
        if owns(WEB_SEARCH) or rules.plan(text, recent=recent.here(), about=about) is not None:
            refusal = await self._submitter(text, session_id, turn_id, hist, about)(text)
            return [refusal or self._begun(session_id)], "delegate"
        return [*before, *page_of.cannot(about, added)], page_of.ROUTE

    async def _talk(self, text: str, first: reply_chain.ReplySource,
                    again: Callable[[], reply_chain.ReplySource],
                    submit: Submit, session_id: str | None = None, *, knows: bool = True) -> AsyncIterator[str]:
        """The reply model's answer. When nothing of it can be said, it is asked once more, without
        being told of the helper: a small model sometimes puts a plain fact, or its answer, in the
        marker, and a person who asked for the capital of France is not told "I didn't catch
        that"."""
        started = time.monotonic()
        for source in (lambda: first, again):
            heard, shape = _Heard(), one.shape(self._app)
            sentences = _until_marker(source().sentences, heard)
            if assembled.on(self._app):
                sentences = one.without_slips(sentences, text, one.of(self._app, session_id or ""))
            if _natural():
                sentences = _shaped(sentences, shape=shape)
            said = False
            async for sentence in sentences:
                said = True
                yield sentence
            last = self.lane.latest_delivered(session_id)       # what the model wrote is no one's words: it knows the whole talk
            if heard.request and dl.needs_lookup(text, heard.request) and not one.is_talk(self._app, text) and (out := goes_out.marked(self._app, text, heard.request, knows=knows) or goes_out.after(last and last.request, text)):
                yield await submit(out) or self._begun(session_id)
                return
            if said:
                self._cut = "length" in (shape.removed or ())
                return
            cause = ("marker" if heard.request is not None else
                     "register:" + ",".join(shape.removed or ()) if heard.sentences else
                     "model_silent")
            late = time.monotonic() - started > ASK_AGAIN_WITHIN_S
            log.warning("voice delegate: nothing to say cause=%s asking_again=%s", cause,
                        source is not again and not late)
            if late:
                return

    async def _ask_dialogs(self, text: str, session_id: str, turn_id: str | None,
                           hist: list[dict] | None) -> DialogReply | None:
        """The dialogs that act on the person's word. The one that waits for an answer is asked
        first; when it lets the turn go, the others may still take it."""
        dialogs = sorted([self.things, self.apple, self.reminders, self.approvals],
                         key=lambda dialog: not dialog.has_pending(session_id))
        said: DialogReply | None = None
        for dialog in dialogs:
            out = await dialog.handle(text, session_id=session_id, turn_id=turn_id, history=hist,
                                      waited=_waited())
            if out is None:
                continue
            said = out if said is None else DialogReply(said.sentences + out.sentences,
                                                        out.answer_normally, out.route)
            if not out.answer_normally:
                break
        return said

    # ------------------------------------------------------------------ routing

    async def _route(self, text: str, offered: DelegateTask | None, submit: Submit,
                     ctx: CallContext, *, screen: bool = False
                     ) -> tuple[list[str] | AsyncIterator[str] | None, str, bool]:
        """(scripted sentences or None for the talker, source, deliver waiting results)."""
        lane = self.lane
        if self._bridged is not None and (took := await self._answered(text, submit, ctx)) is not None:
            return took, "delegate", True
        if (changed := await one.by_words(self._app, text)) is not None:            # "work mode", "take the day off": the mood, and quiet days
            return [changed], "delegate", False
        if offered is not None and dl.is_affirmative(text):
            refusal = await submit(offered.request)
            return [refusal or dl.RERUN_PHRASE], "delegate", True

        intent = dl.detect_intent(text)
        kind = intent.kind if intent is not None else None
        route = reply_chain.route_turn(self._settings, text)
        is_clock = route is not None and route[0] == "clock"
        asked = intent.request if kind is IntentKind.CHANGE else text
        graph = await self.tools.find(asked, ctx.session_id)
        graph = None if is_clock else graph
        local = None if is_clock or graph is not None else local_tools.find(self._app, asked)
        open_task = lane.latest_open()

        if kind is IntentKind.CANCEL and await self._cancel(open_task):
            return [dl.CANCELLED_PHRASE], "cancel", False
        if (kind is IntentKind.CHANGE and not is_clock and local is None and graph is None
                and await self._cancel(open_task)):
            refusal = await submit(goes_out.changed(self._app, intent.request) if background.for_the_web(self._app, intent.request, ctx.session_id) else intent.request)
            return [refusal or dl.CHANGED_PHRASE], "delegate", True
        if kind is IntentKind.RESULTS:
            if lane.get_pending():
                return [], "delivery", True
            working = lane.active()
            if working:
                topic = dl.request_topic(working[-1].request)
                return [dl.STILL_WORKING_PHRASE.format(topic=topic)], "delegate", False
            run = await runs.waiting(self._app, ctx.session_id)
            if run.sentences:
                return list(run.sentences), "delivery", False
            if run.decision:
                return list((await self.approvals.offer(ctx.session_id)).sentences), "approval", False
            if run.working_on is not None:
                topic = dl.request_topic(run.working_on)
                return [dl.STILL_WORKING_PHRASE.format(topic=topic)], "delegate", False
            if assembled.on(self._app) and (last := lane.latest_delivered(ctx.session_id)) is not None:     # told before: told again, and no new search
                topic = dl.request_topic(last.request)
                said, offer = one.again(last, dl.DELIVERY_LEAD.format(topic=topic), reply_chain.split_sentences(last.result or ""), topic)
                self._offered = last if offer else self._offered
                return said, "delivery" if not offer else "delegate", False
            return [dl.NOTHING_WAITING_PHRASE], "delegate", False

        if is_clock:
            return [route[1]], "clock", True
        about_films = graph is None and local is None and movies.wants_web(self._app, asked)
        if about_films and (films := await movies.told(self._app, asked)) is not None:     # what a feed keeps ready
            one.more(self._app, ctx.session_id, ctx.turn_id, films.full)
            return films.sentences, "feeds", True
        if graph is not None:
            if graph.graph.first is not None:
                return self._first_then(graph, asked, ctx), graph.graph.route, True
            return await self.tools.answer(graph, asked, ctx), graph.graph.route, True
        if local is not None:
            tool, args = local
            said = await local_tools.answer(self._app, tool, args, ctx, text)
            if tool.route == CALENDAR and tool.tool == APPLE_EVENTS:
                said = self.rest.told(ctx.session_id, said, screen=screen)
            return said, tool.route, not self.rest.has_pending(ctx.session_id)     # nothing is told after an offer
        own = runs.asks_for_run(text) and await runs.runs_here(self._app)
        if own or about_films or one.looks_up(self._app, text, route) or one.starts(self._app, text, ctx.session_id):
            request = intent.request if kind is IntentKind.CHANGE and intent.explicit else text
            if out := request if own or not background.for_the_web(self._app, request, ctx.session_id) else goes_out.words(self._app, request):
                refusal = await submit(out)
                return [refusal] if refusal else await self._while(text, ctx.session_id), "delegate", True
            if goes_out.orders(request):
                return [goes_out.UNCLEAR], "delegate", False
        return one.outright(self._app, text) or (None, "llm", True)

    async def _while(self, text: str, session_id: str | None) -> list[str]:
        """What is said while the lookup runs: nothing, a line, or one question whose answer it can use (turns/bridge.py)."""
        said = await bridge.plan(self._app, text, plain=self._plain)
        task = self.handed.task if self.handed is not None else None
        self._bridged = (said.slot, task.task_id) if said.slot is not None and task is not None else None
        if said.kind == bridge.USUAL:
            return [self._begun(session_id)]
        return [] if said.kind == bridge.NONE else [said.line if said.slot is not None else cards.Progress(said.line)]

    async def _answered(self, text: str, submit: Submit, ctx: CallContext) -> list[str] | None:
        """The words after a lookup's question: its answer, kept and used; "just tell me"; or None, when they are something else."""
        (slot, task_id), self._bridged = self._bridged, None
        if bridge.skips(text):
            self._plain = True
            return [bridge.SKIPPED]
        if dl.detect_intent(text) is not None or (answer := bridge.answer_of(text)) is None:
            bridge.unanswered(slot)
            return None
        await bridge.keep(self._app, slot, answer, ctx.turn_id)
        task = self.lane.get(task_id)
        if (wish := goes_out.wish(answer)) and slot.again and task is not None and task.status in dl.ACTIVE_STATUSES and self.lane.cancel(task_id):
            return [await submit(goes_out.Out(f"{task.request} ({wish})")) or bridge.noted(answer, again=True)]
        return [bridge.noted(answer)]

    async def _first_then(self, found: Found, asked: str, ctx: CallContext) -> AsyncIterator[str]:
        """The line that says it is being asked, at once, and then the answer."""
        yield found.graph.first(found.args)
        for sentence in await self.tools.answer(found, asked, ctx):
            yield sentence

    async def _cancel(self, open_task: DelegateTask | None) -> bool:
        """Cancel the newest background work, a task of the lane or a run. False when there is none."""
        if open_task is not None:
            self.lane.cancel(open_task.task_id)
            return True
        return await runs.cancel_newest(self._app)

    async def _with_delivery(self, own: AsyncIterator[str], deliver: bool, *, screen: bool = False,
                             only_asked: bool = False) -> AsyncIterator[str]:
        """The turn's own sentences, then what the lane has waiting. On a `screen` nobody listens to a silence, so what
        this turn asked for is waited for until it ends. `only_asked`: nothing that an earlier turn asked for.

        A task is marked delivered as its first sentence is pulled, so a reply the gate stops
        early leaves later results waiting for the next turn. At most one stale result is
        offered per turn, last, because the offer ends in a question."""
        async for sentence in own:
            yield sentence
        if not deliver:
            return
        lane, (turn, talk) = self.lane, self.only_talk
        self.only_talk = (turn, talk and not lane.get_pending())        # what waits is told once, now
        asked = self.handed.task if self.handed is not None else None
        wait_s = dl.THINKER_TIMEOUT_S if screen else getattr(self._settings, "voice_lookup_wait_s", 0)
        if asked is not None and wait_s > 0:
            # What this turn asked for is said in this turn when it comes soon. After that, or when the person
            # speaks first, it waits like any other result.
            try:
                async with asyncio.timeout(wait_s):
                    await lane.wait(asked.task_id)
            except TimeoutError:
                pass
            except asyncio.CancelledError:
                if screen:                      # the person pressed stop, and nobody waits for it any more
                    lane.cancel(asked.task_id)
                raise
            if not screen and asked.status in dl.ACTIVE_STATUSES and (line := one.still(self._app, asked)) is not None:     # said once, then waited on while the client still listens
                yield line
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(one.WAIT_S):
                        await lane.wait(asked.task_id)
                if asked.status in dl.ACTIVE_STATUSES:
                    yield one.left(self._app, asked)
        stale: DelegateTask | None = None
        for task in lane.get_pending():
            if only_asked and task is not asked:
                continue
            if lane.is_stale(task):
                stale = stale or task
                continue
            shown = self._shown.pop(task.task_id, ())
            lane.mark_delivered(task.task_id)
            for card in shown:
                cards.show(card)
            if task.error is None and task is not asked:
                yield dl.DELIVERY_LEAD.format(topic=dl.request_topic(task.request))
            found = _each(reply_chain.split_sentences(task.result or ""))
            if task.error is None and _natural() and not one.by_code(self._app, task):
                # The thinker's summary is the reply model's words: the register's rules, with
                # no reaction, since it follows the scripted lead.
                found = _shaped(found, reaction_allowed=False)
            async for sentence in found:
                yield sentence
        if stale is not None:
            lane.mark_delivered(stale.task_id)
            self._offered = stale
            yield dl.STALE_OFFER.format(topic=dl.request_topic(stale.request))

    def _task_changed(self, task: DelegateTask) -> None:
        """Lane hook: keep the task's row current and tell the app its status."""
        if task.status not in dl.ACTIVE_STATUSES:
            self._contexts.pop(task.task_id, None)
        if task.status is dl.TaskStatus.DONE and task.done_at is not None and task.error is None:
            bridge.timed(task.request, task.done_at - task.created_at)
        if task.status in dl.FINISHED_STATUSES:
            self._shown.pop(task.task_id, None)
        publish_event(TASK_EVENT, {"taskId": task.task_id, "meetingId": task.session_id,
                                       "status": task.status.value})
        try:
            write = asyncio.get_running_loop().create_task(self._task_store.save(task),
                                                           name="delegate-task-row")
        except RuntimeError:
            log.warning("voice delegate: no running loop, task row not written task=%s",
                        task.task_id)
            return
        self._writes.add(write)
        write.add_done_callback(self._writes.discard)

    def forgotten(self) -> None:
        """The person had something forgotten: a lookup that was begun with it, its result, and what was offered or read out go."""
        for task in [*self.lane.active(), *self.lane.get_pending()]:
            self.lane.cancel(task.task_id)
        self._contexts.clear()
        self._shown.clear()
        self._offered = None
        self.closer.forget()
        self.recall.forget()

    def forget(self) -> None:
        """The device now listens for someone else: nothing held here for the person before may
        reach them. Open tasks are cancelled, waiting results and the stale offer are dropped.
        The host calls this inside the previous person's scope, so the rows it updates are theirs."""
        self.forgotten()
        self.reminders.forget()
        self.apple.forget()
        self.rest.forget()
        self.things.forget()
        self.approvals.forget()
        self.occasion.forget()
        self.watch.forget()
        self.routine.forget()
        self.tools.forget()
        with contextlib.suppress(RuntimeError):         # no running loop: nothing runs either
            ending = asyncio.get_running_loop().create_task(runs.forget(self._app), name="runs-forget")
            self._writes.add(ending)
            ending.add_done_callback(self._writes.discard)

    async def drain(self) -> None:
        """Wait for task rows still being written (shutdown and tests)."""
        while self._writes:
            # Gathering writes that have all finished returns without yielding to the loop, so
            # their done callbacks never run: drop what was awaited here, or this never ends.
            pending = list(self._writes)
            await asyncio.gather(*pending, return_exceptions=True)
            self._writes.difference_update(pending)

    def awaiting_answer(self, session_id: str) -> bool:
        """True while a read-back, a question of a dialog or an offer waits for this session's next turn, so
        the host lets a one-word "yes" or "no" through its speech guard."""
        return any(d.has_pending(session_id) for d in (*self._asking, self.occasion, self.watch, self.closer, self.routine))

    @property
    def _asking(self) -> tuple:
        """The dialogs that put a question of their own; an answer goes to the one that did."""
        return self.rest, self.reminders, self.apple, self.things, self.approvals

    async def session_closed(self, session_id: str) -> None:
        """The host closed the session: a read-back still waiting for its yes is declined."""
        await self.reminders.session_closed(session_id)
        await self.apple.session_closed(session_id)
        await self.things.session_closed(session_id)
        await self.approvals.session_closed(session_id)
        self.rest.session_closed(session_id)
        self.closer.session_closed(session_id)
        self.occasion.session_closed(session_id)
        self.recall.session_closed(session_id)
        self.tools.session_closed(session_id)
        one.closed(self._app, session_id)
        live.closed(self._app, session_id)


def _stop(speculation) -> None:
    """An answer that was begun early, and is not needed."""
    if (cancel := getattr(speculation, "cancel", None)) is not None:
        cancel()


async def _prepend_then(prefix: list[str],
                        gen: AsyncIterator[str]) -> AsyncIterator[str]:
    """Yield the prefix sentences first, then everything from gen."""
    for sentence in prefix:
        yield sentence
    async for sentence in gen:
        yield sentence


async def _each(sentences: Sequence[str] | AsyncIterator[str]) -> AsyncIterator[str]:
    async for sentence in one.given(sentences):
        yield sentence


@dataclass
class _Heard:
    """What came of asking the reply model, for the next step and the log."""

    sentences: int = 0
    request: str | None = None       # what stood in its marker, when it used one


async def _until_marker(sentences: AsyncIterator[str], heard: _Heard) -> AsyncIterator[str]:
    """The model's sentences up to a marker that asks to hand the question on. The marker and
    everything after it is never spoken. This runs on what the model wrote, before the register's
    rules: they remove short bracketed text as a stage direction, and took the marker with it."""
    held = ""
    async for sentence in sentences:
        heard.sentences += 1
        text = f"{held} {sentence}" if held else sentence
        held = ""
        heard.request = dl.find_delegate_marker(text)
        if heard.request is not None:
            return
        if dl.has_open_marker(text):
            held = text        # the marker was split at punctuation inside the request
            continue
        yield text
    if held:                   # a marker the model never closed
        heard.request = dl.after_open_marker(held)
