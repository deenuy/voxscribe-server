"""Voice sessions of clients elsewhere, and one turn of them (VOX-RPL-013, VOX-WAK-013).

A client on another machine hears the person and speaks; the engine is given the words of each turn
and answers with sentences the gate has decided. Between turns the engine keeps what the voice host
keeps for its own microphone: the conversation, the facts the person stated, a read-back waiting
for its yes, the length they asked for and their background work. A session is a voice session like
any other: a meeting of its own, one tenant's, with its transcript, turns, replies and gate records.

A session starts with a turn that names none (or one that has ended) and ends with a closing phrase
and its farewell, at the profile's turn cap, or when no turn has come for the idle limit. One turn
runs at a time. A new one stops a reply still in progress: the person has spoken over it.

One turn:

    1. closing phrase      one farewell, then the session ends
    2. "stop", "wait"      after an interrupted reply: nothing is said, the session goes on
    3. spoken controls     repeat and length are answered here. Pace, volume and "hold on" belong to
                           whatever speaks, so they are only named in the route: control.<name>
    4. router.py           reminders, timers, clock, local tools, background work, then the
                           reply model

The heard record is written before anything else, and each sentence's evaluation before it is sent.
What came due while no client was listening is said after the first reply of the next session.

What was played is known only where the sound is. The client says it afterwards (heard(), heard.py): after an
interruption the conversation and the stored reply then hold what the person heard. Until it does, and for a client
that never does, they hold what was sent, and the end of a reply in the room is estimated from its length, for the
read-back window and the idle limit.

While the person's last pause is still being judged the client may send the words so far (draft(), drafts.py), and the
reply model starts on them. Nothing else does: no rule, no tool and no record.

Nothing here logs what was said: identifiers, routes, counts and times only.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from voxscribe.session.ports import ReplyOutcome, ReplyStream, TranscriptSegment, TurnRecord

from app.local import gate as floor
from app.local.cards import Card, Preview, collecting
from app.local.gate_records import ENDED_CATEGORY
from app.local.observability import spans
from app.local.observability import trace as traces
from app.local.observability.tracer import tracer
from app.local.occasions import answers as occasion_answers
from app.local.tools import audit
from app.local.tools import runtime as tool_runtime
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext
from app.local.turns import heard as hearing
from app.local.turns import one
from app.local.turns.drafts import Drafts
from app.local.turns.due import CLIENT_DEVICE, owed_lines
from app.local.turns.text_reply import Late, Sentence, TextReply
from app.local.voice import expression
from app.local.voice import reminder_store as rs
from app.local.voice import spoken_time as st
from app.local.voice.adapters.delegate_ollama import OllamaDelegate
from app.local.voice.adapters.gate_policy import (
    CorePolicyGate,
    TurnGate,
    ledger_required,
    session_policy,
)
from app.local.voice.adapters.scope import TenantSessionScope
from app.local.voice.adapters.store_postgres import ClientSessionStore, PostgresDelegateTaskStore
from app.local.voice.barge_in import Interruption, interruption_note
from app.local.voice.controls import ACK_CUE, ControlIntent, ControlState, detect_control
from app.local.voice.due_scheduler import DEFAULT_MISSED_WINDOW
from app.local.voice.host import (
    SessionBinding,
    SessionContext,
    VoiceConfig,
    is_closing,
    is_stop_speaking,
    session_in_scope,
)
from app.local.voice.memory import MemoryStore, prompt_prefix

log = logging.getLogger("app.local.turns.sessions")

CLIENT_DETECTOR = "client"       # wake_events.detector: the wake was accepted on the client

# The room, as far as the engine can tell from here: how fast a voice speaks, and what lies between
# a sentence leaving the engine and being heard, or a word being said and arriving as text
# (synthesis, the network, the recognizer).
WORDS_PER_S = 2.5
CLIENT_DELAY_S = 2.0
# The client ends its own wait at the profile's idle limit, measured in listening. The engine keeps
# the session this much longer, for a turn that was already being spoken then.
IDLE_GRACE_S = 30.0
SCREEN_ANSWER_S = 120.0          # how long a preview on a screen waits for its yes. By voice it is the read-back window
RUN_ANSWER_S = 110.0             # the client waits a minute for background work of this conversation (voice_client/runs.py), and then says so
MAX_UNREPORTED = 64              # replies kept for the client to say what was heard of them
MAX_OPEN_SESSIONS = 8            # per tenant; past it the one unused longest is closed

READBACK_LOST_LINE = "I'd stopped waiting for that answer, so nothing was changed. Please ask me again."
# A success line is true of the turn that has its receipt. Said again in a later turn it would be
# replaced by "I haven't set anything", which is not true either, so the person is told how to ask.
REPEAT_ACTION_LINE = "Ask me what reminders or timers you have, and I'll read them out."

ROUTE_CLOSING = "closing"
ROUTE_STOP = "stop"
ROUTE_REPEAT = "repeat"
ROUTE_LENGTH = "length"
ROUTE_CONTROL = "control."       # + slower, faster, volume_up, volume_down, hold
ROUTE_LOST = "readback_lost"
ROUTE_DELEGATE = "delegate"
ROUTE_GATE_FAULT = "gate_fault"


@dataclass(frozen=True)
class Done:
    """How a turn ended, for the client."""

    turn_id: str
    session_id: str
    route: str
    policy_version: str
    end_session: bool
    run_id: str | None = None
    told: tuple[str, ...] = ()       # notifications whose lines are in this reply: whoever plays it reports on them
    cards: tuple[Card, ...] = ()     # what the answer looks like on a screen (cards.py)


class RunningTurn:
    """One turn, running in a task of its own so that it can be stopped whoever is reading it."""

    def __init__(self, session_id: str, turn_id: str, *, screen: bool = False, show: bool = False,
                 answers: str | None = None, about: str | None = None, drafted: tuple[str, int] | None = None, keep: bool = False) -> None:
        self.session_id, self.keep, self.first_index = session_id, keep, 0       # kept.py: it goes on without a reader, and the number of its first sentence
        self.turn_id = turn_id
        self.screen = screen             # the answer is read on a screen: it comes with cards
        self.answers = answers           # the turn whose preview these words answer
        self.show = show                 # it is heard, and whoever hears it also looks at a screen
        self.collected: list[Card] = []  # the cards as the answer makes them
        self.source = ""                 # who answers, known before the first sentence
        self.first_ms: int | None = None # from the request to the first sentence
        self._began = time.monotonic()
        self.about = about               # the tool whose page they were typed on
        self.drafted = drafted           # the last draft of these words
        self.cards: tuple[Card, ...] = ()
        self.task: asyncio.Task | None = None
        self.route = ""
        self.end_session = False
        self.sentences: list[Sentence] = []
        self.stands_from = 0             # a reply that broke leaves only its fail-closed line
        self.complete = self.owed = False        # nothing cut it short; a line from before, which is given once, went out with it
        self.settling = False            # everything has been said; what is left is the engine's
        self.done: Done | None = None
        self.told: list[str] = []
        self._changed = asyncio.Event()

    def emit(self, sentence: Sentence) -> None:
        if self.first_ms is None:
            self.first_ms = int((time.monotonic() - self._began) * 1000)
        self.sentences.append(sentence)
        self._changed.set()

    def to_see(self) -> tuple[Card, ...]:
        """What goes with a spoken answer, once its first sentence has passed the gate. Every title in it has been asked about
        on its own (cards.py). A preview is left out: by voice it is read back, and answered by voice."""
        first = next((s for s in self.sentences if not isinstance(s.text, Late)), None)
        if first is None or first.decision != "pass":
            return ()
        return tuple(c for c in self.collected if not isinstance(c, Preview))

    def finish(self, done: Done) -> None:
        self.done = done
        self._changed.set()

    def stop(self) -> None:
        """Stop the reply. No effect once everything has been said."""
        if self.task is not None and not self.settling:
            self.task.cancel()

    async def follow(self, gone: Callable[[], Awaitable[None]]) -> AsyncIterator[Sentence]:
        """The sentences as they are decided, from the first. Leaving early stops the reply, and so
        does the client leaving: `gone` returns when it has. A turn with `keep` goes on without a reader."""
        n = 0
        left = asyncio.ensure_future(gone())
        try:
            while True:
                while n < len(self.sentences):
                    n += 1
                    yield self.sentences[n - 1]
                if self.done is not None:
                    return
                self._changed.clear()
                changed = asyncio.ensure_future(self._changed.wait())
                await asyncio.wait({changed, left}, return_when=asyncio.FIRST_COMPLETED)
                changed.cancel()
                if left.done():
                    return
        finally:
            left.cancel()
            if not self.keep:
                self.stop()


@dataclass
class ClientSession:
    context: SessionContext
    delegate: OllamaDelegate
    opened_at: float
    control: ControlState = field(default_factory=ControlState)
    memory: MemoryStore = field(default_factory=MemoryStore)
    turn_n: int = 0
    last_reply: list[str] = field(default_factory=list)
    quiet_at: float | None = None        # when the last reply is over in the room, as estimated
    used_at: float = 0.0
    owes_lines: bool = True              # what came due before it is still to be said
    ended: bool = False
    turn: RunningTurn | None = None      # the last one, running or not
    preview: tuple[str, float] | None = None     # the turn whose preview waits on the screen, and until when
    idle: asyncio.TimerHandle | None = None
    admission: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def id(self) -> str:
        return self.context.session_id


def speaking_s(text: str) -> float:
    return len(text.split()) / WORDS_PER_S


_each = one.given           # without a long dash


def client_sessions(app) -> ClientSessions:
    sessions = getattr(app.state, "client_sessions", None)
    if sessions is None:
        sessions = app.state.client_sessions = ClientSessions(app)
    return sessions


class ClientSessions:
    def __init__(self, app, *, store=None, delegate: Callable[[], OllamaDelegate] | None = None,
                 gate=None, scope=None, now: Callable[[], float] = time.monotonic) -> None:
        self._app = app
        self._store = store or ClientSessionStore(app)
        self._tasks = PostgresDelegateTaskStore(app)
        self._delegate = delegate or (lambda: OllamaDelegate(app))
        self._gate = gate or CorePolicyGate(session_policy(app))
        self._scope = scope or TenantSessionScope(app)
        self._now = now
        profile = getattr(app.state, "profile", None)
        settings = getattr(app.state, "settings", None)
        self.config = (VoiceConfig.from_profile(profile, settings=settings) if profile is not None
                       else VoiceConfig.from_settings(settings))
        if product_mode(app) == "personal":     # a talk ends when the person stops talking, and not at its twentieth turn, the profile's default
            self.config = replace(self.config, max_turns=0)
        self._open: dict[str, ClientSession] = {}
        # Delegates of ended sessions with background work still open, for the tenant's next one.
        self._kept: dict[str | None, list[OllamaDelegate]] = {}
        self._recovered: set[str | None] = set()     # tenants whose unheard work was read back
        self._farewell: dict[str | None, str] = {}   # the last one said, per tenant
        self._jobs: set[asyncio.Task] = set()
        self._spoken: OrderedDict[tuple[str | None, str], hearing.Spoken] = OrderedDict()    # by tenant and turn
        self._drafts = Drafts()
        self._warmer: OllamaDelegate | None = None   # set by stay_warm()
        self._warm_task: asyncio.Task | None = None

    # ------------------------------------------------------------------ the reply model

    def stay_warm(self) -> None:
        """From the start of the engine, keep the reply model loaded with the instructions a reply
        carries, as the voice host does while it is armed: a client says nothing before its first
        turn, and a model that has to be loaded then answers seconds late."""
        if self._warm_task is None:
            self._warmer = self._delegate()
            self._warm_task = asyncio.create_task(self._stay_warm(), name="client-stay-warm")

    async def _stay_warm(self) -> None:
        every = self.config.keep_warm_s
        while True:
            if not self._open:                   # never during a conversation: it keeps the model warm, and what was read of it would be read again
                await self._warmer.warm()
            if every <= 0:
                return
            await asyncio.sleep(every)

    async def _warm_for(self, s: ClientSession) -> None:
        """Read this session's own instructions (its assistant's name), for its next turn and the
        next session."""
        with self._scope.bound(s.context.binding), session_in_scope(s.context):
            await self._warmer.warm()

    # ------------------------------------------------------------------ turns

    async def start(self, text: str, *, session_id: str | None = None, turn_id: str | None = None,
                    tenant: str | None = None, identity=None, screen: bool = False, show: bool = False,
                    answers: str | None = None, about: str | None = None,
                    heard: tuple[str, hearing.Report] | None = None, drafted: tuple[str, int] | None = None) -> RunningTurn:
        """Start the turn whose words are `text`. A session id that is unknown, has ended or is
        another tenant's starts a new session, and the caller cannot tell which it was.
        `turn_id` lets a client send a turn again when it did not get the answer: a turn that ran
        to its end is not run twice, its sentences are returned as they were decided.

        `screen`: the answer is read and not heard, so it has cards, and a preview waits longer for its yes.
        `show`: it is heard, and what it looks like goes with it. `answers` is the turn whose preview the person answered on the screen. A yes to any other, or one that
        comes too late, does nothing and says so. `heard` is a report on an earlier turn that has not reached
        the engine by itself yet: it counts before these words are answered. `drafted` is the last draft of these words
        that the client sent, as (utterance, revision): any other is an old one."""
        if drafted is not None:
            self._drafts.close(tenant, drafted[0])
        if heard is not None:
            await self.heard(*heard, tenant=tenant)
        again = self.sent_before(tenant, turn_id)
        if again is not None:
            await asyncio.wait({again.task})
            if again.complete:
                log.info("turn: sent again, answered as before session_id=%s", again.session_id)
                return again
            turn_id, session_id = None, session_id or again.session_id
        return await self.begin(text, session_id, turn_id, tenant, identity, screen=screen, show=show, answers=answers, about=about, drafted=drafted)

    async def begin(self, text: str, session_id: str | None, turn_id: str | None, tenant: str | None, identity, **how) -> RunningTurn:
        while True:
            session = self._open.get(session_id or "")
            if session is None or session.context.tenant != tenant:
                session = await self._open_session(tenant, identity)
            async with session.admission:
                if session.ended:
                    continue
                if session.turn is not None:
                    session.turn.stop()
                    await asyncio.wait({session.turn.task})
                    if session.ended:               # it was the last turn of its session
                        continue
                if session.idle is not None:
                    session.idle.cancel()
                turn = session.turn = RunningTurn(session.id, turn_id or str(uuid.uuid4()), **how)
                previous = session_id if session.id != session_id else None
                turn.task = asyncio.create_task(self._run(session, turn, text, previous), name="client-turn")
                return turn

    def sent_before(self, tenant: str | None, turn_id: str | None) -> RunningTurn | None:
        return next((s.turn for s in self._open.values() if s.turn is not None
                     and s.turn.turn_id == turn_id and s.context.tenant == tenant), None)

    async def _run(self, s: ClientSession, turn: RunningTurn, text: str,
                   previous: str | None) -> None:
        try:
            with self._scope.bound(s.context.binding), session_in_scope(s.context), collecting() as cards:
                turn.collected = cards
                await self._turn(s, turn, text, previous)
            turn.cards = self._to_show(s, turn, cards)
            turn.complete = True
        except asyncio.CancelledError:
            log.info("turn: stopped session_id=%s turn=%d", s.id, s.turn_n)
        except Exception as exc:  # noqa: BLE001 - the client is told the turn is over
            log.error("turn: failed session_id=%s error=%s", s.id, type(exc).__name__)
            if not turn.sentences:
                turn.emit(Sentence(self._gate.fail_closed_phrase, "replace",
                                   ENDED_CATEGORY["failed"]))
        finally:
            now = self._now()
            said = " ".join(x.text for x in turn.sentences)
            s.used_at, s.quiet_at = now, now + CLIENT_DELAY_S + speaking_s(said)
            handed = s.delegate.handed if turn.route == ROUTE_DELEGATE else None
            if turn.end_session:
                self._end(s, "closing phrase or turn cap")
            else:
                self._wait_for_next(s)
            turn.finish(Done(turn.turn_id, s.id, turn.route, self._gate.policy_version,
                             turn.end_session, handed.run_id if handed is not None else None, tuple(turn.told), turn.cards))
            if (s.turn_n == 1 and self._warmer is not None
                    and not self._warmer.is_warm_as(s.context)):
                self._job(self._warm_for(s), "client-session-warm")

    async def _turn(self, s: ClientSession, turn: RunningTurn, text: str,
                    previous: str | None) -> None:
        started, began_at = self._now(), datetime.now(UTC)
        started_ms = int(started * 1000)
        ctx = s.context
        # For the read-back window: when the last reply was over in the room, and when these words
        # began. The end of the person's turn is the pause the client waited for.
        ctx.reply_ended_mono = s.quiet_at
        ctx.speech_onset_mono = started - speaking_s(text) - CLIENT_DELAY_S - self.config.end_of_turn_pause_s
        waiting, s.preview = s.preview, None
        seen = turn.answers is not None and waiting is not None and waiting[0] == turn.answers and started <= waiting[1]
        if seen:                         # they read it on the screen: how long that took is not silence
            ctx.reply_ended_mono = ctx.speech_onset_mono
        interrupted, ctx.barge_in = ctx.barge_in, False
        if interrupted and is_stop_speaking(text):
            turn.settling, turn.route = True, ROUTE_STOP
            traces.unanswered(self._app, turn_id=turn.turn_id, session_id=s.id, route=turn.route)
            return
        closing = is_closing(text, self.config.wake_phrase, ctx.settings.end_phrases)
        control = ControlIntent.NONE if closing else detect_control(text)
        s.turn_n += 1
        ctx.usable_turns += 1
        turn.end_session = closing or 0 < self.config.max_turns <= s.turn_n
        if control not in (ControlIntent.NONE, ControlIntent.REPEAT, ControlIntent.SHORTER,
                           ControlIntent.LONGER):
            turn.settling, turn.route = True, f"{ROUTE_CONTROL}{control.value}"
            traces.unanswered(self._app, turn_id=turn.turn_id, session_id=s.id, route=turn.route)
            return

        record = await self._store.begin_turn(s.id, s.turn_n, text, turn_id=turn.turn_id)
        gate = TurnGate.for_turn(self._gate, record)
        reply = TextReply(gate, user_text=text,
                          receipts=lambda: self._store.turn_receipts(s.id, record.turn_id),
                          record=lambda: self._store.record_decisions(record),
                          ledger_required=ledger_required(getattr(record.handle, "policy", None)),
                          now_ms=lambda: int(self._now() * 1000))
        in_history = False               # a control is not part of the conversation
        asked: list[ReplyStream] = []    # the router's answer, when it was asked

        async def ask() -> ReplyStream:
            asked.append(await self._ask(s, record, text, interrupted))
            turn.source = _route_of(asked[0])
            return asked[0]

        ended = "cancelled"
        try:
            if gate.faulted:
                turn.route, source = ROUTE_GATE_FAULT, self._scripted(gate.fail_closed_phrase)
            elif closing:
                await occasion_answers.stopped(self._app, text)
                turn.route, source = ROUTE_CLOSING, self._scripted(self._pick_farewell(ctx))
            elif control is ControlIntent.REPEAT:
                turn.route, source = ROUTE_REPEAT, self._scripted(*_repeatable(s.last_reply))
            elif control is not ControlIntent.NONE:
                turn.route, source = ROUTE_LENGTH, None
                (s.control.apply_shorter if control is ControlIntent.SHORTER
                 else s.control.apply_longer)()
                if (ack := await reply.scripted(ACK_CUE)) is not None:
                    turn.emit(ack)
            elif (turn.answers is not None and not seen
                  or previous is not None and await self._answers_lost_readback(previous, text)):
                turn.route, source = ROUTE_LOST, self._scripted(READBACK_LOST_LINE)
                in_history = True
            else:
                source, in_history = ask, True
            if source is not None:
                async for sentence in reply.sentences(source, late=s.delegate.closer.if_late(s.id, text) if source is ask and not turn.screen else None):
                    turn.emit(sentence)
            ended = "failed" if reply.failed else "complete"
        except asyncio.CancelledError:
            ctx.barge_in = True
            raise
        finally:
            turn.settling = True
            if asked:
                turn.route = (ROUTE_DELEGATE if s.delegate.handed is not None
                              else _route_of(asked[0]))
            if reply.failed:
                turn.stands_from = len(turn.sentences) - 1
            entry = None
            if in_history:
                ctx.history.append({"role": "user", "content": text})
                if reply.text:
                    entry = {"role": "assistant", "content": reply.text}
                    ctx.history.append(entry)
                    s.last_reply = [x.text for x in reply.sent]
            ctx.played_text = reply.text if ctx.barge_in else ""
            early = self._drafts.outcome(ctx.tenant) if not turn.screen else None     # not taken by now: a rule answered
            if (trace := traces.current()) is not None:
                trace.route = turn.route
                if early is not None:
                    trace.add("draft", status=early.what, duration_ms=early.lead_ms, tries=early.started)
            if not turn.screen:
                self._await_report(turn.turn_id, hearing.Spoken(s, record, [x.text for x in reply.sent], entry, began_at))
            await self._keep(s, record, reply, text, started, started_ms, ended)
            one.keep_later(self._app, s.id, text, reply.text, s.delegate.model, wanted=in_history and not reply.failed, turn=turn.turn_id)
        # Never between a question and its answer, and never beside the answer on a tool's page: a conversation tells it.
        if s.owes_lines and turn.about is None and not turn.end_session and not s.delegate.awaiting_answer(s.id):
            s.owes_lines = False
            await self._say_owed(turn)
        log.info("turn: route=%s sentences=%d replaced=%d ended=%s session_id=%s turn=%d ms=%d",
                 turn.route, len(turn.sentences),
                 sum(1 for x in turn.sentences if x.decision == "replace"), turn.end_session,
                 s.id, s.turn_n, int(self._now() * 1000) - started_ms)

    def _to_show(self, s: ClientSession, turn: RunningTurn, cards: list[Card]) -> tuple[Card, ...]:
        """The turn's cards, for a screen. None when the gate put a line of its own in the place of any sentence."""
        if not turn.screen or any(x.decision != "pass" for x in turn.sentences):
            return ()
        if not any(isinstance(c, Preview) for c in cards) or turn.end_session:
            return tuple(cards)
        s.preview = (turn.turn_id, self._now() + SCREEN_ANSWER_S)
        until = datetime.now(UTC) + timedelta(seconds=SCREEN_ANSWER_S)
        return tuple(c.model_copy(update={"expiresAt": until}) if isinstance(c, Preview) else c for c in cards)

    async def _ask(self, s: ClientSession, record: TurnRecord, text: str,
                   interrupted: bool) -> ReplyStream:
        """The router's answer, with what the session adds to the reply model's instructions."""
        ctx = s.context
        prefix = prompt_prefix(s.memory, s.control, text, s.turn_n)
        note = interruption_note(ctx.played_text) if interrupted else None
        # A draft was asked with what this conversation adds to the instructions. What this turn alone adds, it does not know.
        turn = s.turn
        early = self._drafts.take(ctx.tenant, s.id if s.turn_n > 1 else None, text, revision=turn.drafted,
                                  usable=not (note or turn.about)) if turn is not None and not turn.screen else None
        return await s.delegate.reply(text, s.id, turn_id=record.turn_id, speculation=early,
                                      history=ctx.history or None, system_note=note,
                                      system_prefix=prefix, screen=s.turn is not None and s.turn.screen,
                                      about=s.turn.about if s.turn is not None else None)

    @staticmethod
    def _scripted(*lines: str) -> Callable[[], Awaitable[ReplyStream]]:
        async def source() -> ReplyStream:
            return ReplyStream(sentences=_each(lines), source="scripted")
        return source

    def _pick_farewell(self, ctx: SessionContext) -> str:
        options = expression.farewells(ctx.expressiveness)
        name = expression.pick(options, self._farewell.get(ctx.tenant))
        self._farewell[ctx.tenant] = name
        return one.farewell(self._app, ctx.session_id, options[name])

    async def _answers_lost_readback(self, previous: str, text: str) -> bool:
        """True for a yes or a no to a read-back that ended with the client's previous session (the
        idle limit, or the engine restarted). Nothing was set and nothing will be: the person is
        told, or the reply model would make conversation out of a yes it knows nothing about."""
        kind, more = st.classify_reply(text)
        if kind not in (st.ReplyKind.YES, st.ReplyKind.NO) or more:
            return False
        try:
            waiting = await self._store.unanswered_readback(previous)
        except Exception:  # noqa: BLE001 - answered as any other turn
            log.exception("turn: the previous session's last step was not read")
            return False
        if waiting is None:
            return False
        tool, turn_id, still_open = waiting
        if still_open:
            await tool_runtime.record(self._app, tool, CallContext(previous, turn_id),
                                      status=audit.DECLINED, reason="engine_restarted")
        return True

    async def _say_owed(self, turn: RunningTurn) -> None:
        """What came due while no client was listening, after the first reply (VOX-TLS-008)."""
        clock = getattr(self._app.state, "clock", None)
        now = clock() if clock is not None else datetime.now(UTC)
        window = getattr(getattr(self._app.state, "settings", None), "reminder_missed_window_s",
                         None)
        try:
            async for sentence in owed_lines(
                    self._app, rs.ReminderStore.for_voice(self._app), now,
                    timedelta(seconds=window) if window else DEFAULT_MISSED_WINDOW):
                turn.owed, turn.told = True, [*turn.told, *([sentence.told] if sentence.told else [])]
                turn.emit(sentence)
        except Exception:  # noqa: BLE001 - the reply stands without them
            log.exception("turn: owed lines not read")

    async def _keep(self, s: ClientSession, record: TurnRecord, reply: TextReply, text: str,
                    started: float, started_ms: int, ended: str) -> None:
        """The turn's records: the gate's outcome first, then the conversation as it can be read."""
        await self._store.flush_gate_records(record, decision=reply.decision,
                                             category=reply.category, ended=ended)
        end_ms = max(0, int((started - s.opened_at) * 1000))
        await self._store.add_segment(s.id, TranscriptSegment(
            id=str(uuid.uuid4()), text=one.remembering.as_kept(text), end_ms=end_ms,
            start_ms=max(0, end_ms - int(speaking_s(text) * 1000))))
        outcome = ReplyOutcome(decision=reply.decision, category=reply.category, text=reply.text,
                               sentences=[x.text for x in reply.sent], started_ms=started_ms,
                               first_sentence_ms=reply.first_sentence_ms)
        cut = Interruption(reply.text, reply.text) if ended == "cancelled" else None
        await self._store.add_turn(record, outcome, turn_end_ms=started_ms, interruption=cut)

    # ------------------------------------------------------------------ what was heard

    def _await_report(self, turn_id: str, spoken: hearing.Spoken) -> None:
        self._spoken[(spoken.session.context.tenant, turn_id)] = spoken
        while len(self._spoken) > MAX_UNREPORTED:
            self._spoken.popitem(last=False)

    async def heard(self, turn_id: str, report: hearing.Report, *, tenant: str | None) -> bool:
        """The client says what was heard of the reply to `turn_id`. Counted once, however often it is sent: False
        when it was counted before, or the turn is not known (any more)."""
        if report.unfounded:
            owner = next((s for s in self._open.values() if s.context.tenant == tenant and s.turn is not None
                          and s.turn.turn_id == turn_id), None)
            if owner is not None:
                with self._scope.bound(owner.context.binding):
                    tracer(self._app).emit(trace=spans.trace_id(turn_id), kind="interruption", status="unfounded",
                                           attributes={"turn": turn_id, "session": owner.id})
            return owner is not None
        last = next((s.turn for s in self._open.values() if s.turn is not None and s.turn.turn_id == turn_id
                     and s.context.tenant == tenant), None)
        if last is not None and not last.task.done():
            if report.cut:
                last.stop()
            await asyncio.wait({last.task})
        spoken = self._spoken.pop((tenant, turn_id), None)
        if spoken is None:
            return False
        s, text = spoken.session, hearing.played(spoken.sentences, report.clauses)
        with self._scope.bound(s.context.binding):
            for step in hearing.steps(report, spoken):
                more = step.pop("attributes", {})
                tracer(self._app).emit(trace=spans.trace_id(turn_id), attributes={"turn": turn_id, "session": s.id, "sound": report.sound, **more}, **step)
            if report.cut and report.clauses < hearing.total(spoken.sentences):
                await one.heard_only(self._app, s.id, turn_id, text, self._store.heard_only(spoken.record, played=text, full=" ".join(spoken.sentences)))
        if report.cut and spoken.entry is not None:
            spoken.entry["content"] = text
            s.context.history[:] = [e for e in s.context.history if e is not spoken.entry or text]
        if last is not None and s.turn is last and not s.ended:     # nothing was said since
            s.context.barge_in, s.context.played_text = report.cut, text if report.cut else ""
            s.used_at = s.quiet_at = self._now()        # the room is quiet now: known, and not estimated any more
            if s.idle is not None:
                s.idle.cancel()
            self._wait_for_next(s)
        log.info("turn: heard clauses=%d cut=%s waited_ms=%s session_id=%s", report.clauses, report.cut,
                 report.waited_ms, s.id)
        return True

    # ------------------------------------------------------------------ a head start

    async def draft(self, text: str, *, session_id: str | None, tenant: str | None, identity=None,
                    utterance: str | None = None, revision: int = 0) -> bool:
        """Start the reply model on words that may still change. False when a rule will answer them, when this conversation
        needs more than the plain instructions now, outside the personal product, and with VOXSCRIBE_HEAD_START=off here."""
        if (product_mode(self._app) != "personal" or getattr(getattr(self._app.state, "settings", None), "head_start", None) is False
                or not self._drafts.may_begin(tenant, utterance, revision)):
            return False
        s = self._open.get(session_id or "")
        if s is not None:
            if (s.context.tenant != tenant or s.context.barge_in or s.delegate.awaiting_answer(s.id)
                    or s.turn is not None and s.turn.done is None):
                return False
            context, delegate = s.context, s.delegate
        else:
            binding = self._binding(tenant, identity)
            with self._scope.bound(binding):
                context = SessionContext(binding=binding, settings=await self._scope.prepare(binding),
                                         expressiveness=self.config.expressiveness)
            delegate = self._warmer or self._delegate()
        if (is_closing(text, self.config.wake_phrase, context.settings.end_phrases)
                or detect_control(text) is not ControlIntent.NONE or not delegate.is_for_model(text)):
            return False
        if not self._drafts.may_begin(tenant, utterance, revision):      # the turn, or a later draft, came meanwhile
            return False
        with self._scope.bound(context.binding), session_in_scope(context):
            started = delegate.speculate(text, context.history or None, prompt_prefix(s.memory, s.control, "", s.turn_n) if s is not None else None)
        self._drafts.keep(tenant, s.id if s is not None else None, text, started, utterance, revision)
        return True

    def withdraw(self, utterance: str, revision: int, *, tenant: str | None) -> bool:
        """The person went on speaking: stop what was started on their words."""
        return self._drafts.withdraw(tenant, utterance, revision)

    # ------------------------------------------------------------------ sessions

    def _binding(self, tenant: str | None, identity) -> SessionBinding:
        return SessionBinding(
            tenant=tenant, device=CLIENT_DEVICE,
            product=getattr(getattr(self._app.state, "profile", None), "mode", "") or "",
            organization=getattr(identity, "organization", None),
            role=getattr(identity, "role", None))

    async def _open_session(self, tenant: str | None, identity) -> ClientSession:
        binding = self._binding(tenant, identity)
        mine = [s for s in self._open.values() if s.context.tenant == tenant]
        if len(mine) >= MAX_OPEN_SESSIONS:
            idle = [s for s in mine if s.turn is None or s.turn.done is not None]
            if idle:
                self._end(min(idle, key=lambda s: s.used_at), "too many open")
        with self._scope.bound(binding):
            settings = await self._scope.prepare(binding)
            context = SessionContext(binding=binding, settings=settings, voice_id=settings.voice_id,
                                     speed=settings.speed,
                                     expressiveness=self.config.expressiveness,
                                     profile_version=self._scope.profile_version())
            with session_in_scope(context):
                context.session_id = await self._store.create_session(1.0,
                                                                      detector=CLIENT_DETECTOR)
                kept = self._kept.get(tenant)
                delegate = kept.pop(0) if kept else self._delegate()
                if tenant not in self._recovered:
                    self._recovered.add(tenant)
                    for task, age_s in await self._tasks.undelivered(CLIENT_DEVICE):
                        delegate.lane.adopt(task, age_s=age_s)
        now = self._now()
        session = ClientSession(context, delegate, opened_at=now, used_at=now)
        self._open[session.id] = session
        log.info("client session: open session_id=%s tenant=%s", session.id, tenant)
        return session

    def _wait_for_next(self, s: ClientSession) -> None:
        """End the session when no turn comes. The client's own wait is the profile's idle limit
        from the end of the reply; past it, it needs the wake phrase again."""
        limit = s.quiet_at - s.used_at + self.config.conv_idle_s + IDLE_GRACE_S
        handed = getattr(s.delegate, "handed", None)
        limit = max(limit, SCREEN_ANSWER_S + CLIENT_DELAY_S if s.preview is not None else 0.0, RUN_ANSWER_S if handed is not None and handed.run_id else 0.0)
        s.idle = asyncio.get_running_loop().call_later(
            limit, self._end, s, "idle", context=contextvars.Context())

    def _end(self, s: ClientSession, reason: str) -> None:
        """The session takes no more turns; what is left to write is written in the background."""
        if s.ended:
            return
        s.ended = True
        if s.idle is not None:
            s.idle.cancel()
        self._open.pop(s.id, None)
        tenant = s.context.tenant
        if s.delegate.lane.has_open():
            self._kept.setdefault(tenant, []).append(s.delegate)
        log.info("client session: ended session_id=%s reason=%s turns=%d", s.id, reason, s.turn_n)
        self._job(self._close(s), "client-session-close")

    def _job(self, work, name: str) -> None:
        job = asyncio.get_running_loop().create_task(work, name=name,
                                                     context=contextvars.Context())
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)

    async def _close(self, s: ClientSession) -> None:
        with self._scope.bound(s.context.binding), session_in_scope(s.context):
            try:
                await s.delegate.session_closed(s.id)   # a read-back still waiting is declined
            except Exception:  # noqa: BLE001 - the session closes all the same
                log.exception("client session: a read-back was not declined session_id=%s", s.id)
            close = self._store.close_session if s.context.usable_turns \
                else self._store.discard_session
            await close(s.id)

    async def settle(self) -> None:
        """Wait for sessions being closed (tests and erase)."""
        while self._jobs:
            jobs = list(self._jobs)
            await asyncio.gather(*jobs, return_exceptions=True)
            # Gathering jobs that have all finished does not yield to the loop, so their done
            # callbacks may not have run: without this the loop would never end.
            self._jobs.difference_update(jobs)

    async def forget(self, tenant: str | None) -> None:
        """The tenant's data is being erased: stop their turns and drop their sessions and
        background work, writing nothing more for them once this returns."""
        mine = [s for s in self._open.values() if s.context.tenant == tenant]
        self._drafts.drop(tenant)
        for key in [k for k in self._spoken if k[0] == tenant]:
            del self._spoken[key]
        for s in mine:
            s.ended = True
            self._open.pop(s.id, None)
            if s.turn is not None and not s.turn.task.done():
                s.turn.task.cancel()
                await asyncio.wait({s.turn.task})
            if s.idle is not None:
                s.idle.cancel()
        delegates = [*(s.delegate for s in mine), *self._kept.pop(tenant, [])]
        with self._scope.bound(SessionBinding(tenant=tenant)):
            for delegate in delegates:
                open_ids = [t.task_id for t in delegate.lane.active()]
                delegate.forget()
                for task_id in open_ids:
                    await delegate.lane.wait(task_id)
                await delegate.drain()
        await self.settle()
        self._farewell.pop(tenant, None)

    async def stop(self) -> None:
        """The engine is stopping: no timer or turn outlives it. Sessions left open are closed at
        the next start (finalize.recover_unfinished), and unheard work is read back then."""
        if self._warm_task is not None:
            self._warm_task.cancel()
        self._drafts.drop_all()
        running = [s.turn.task for s in self._open.values() if s.turn is not None and not s.turn.task.done()]
        for s in self._open.values():
            if s.idle is not None:
                s.idle.cancel()
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        for s in self._open.values():
            if s.idle is not None:
                s.idle.cancel()
        await self.settle()
        for delegate in [*(s.delegate for s in self._open.values()),
                         *(d for kept in self._kept.values() for d in kept)]:
            await delegate.drain()
        self._open.clear()


def _route_of(stream: ReplyStream) -> str:
    """An answer begun early is the reply model's like any other."""
    return "llm" if stream.source == "pre_stream" else stream.source


def _repeatable(sentences: list[str]) -> list[str]:
    """The last reply as it can be said again: a claim of an action has no receipt in this turn."""
    if any(floor.find_action_claim(sentence) for sentence in sentences):
        return [REPEAT_ACTION_LINE]
    return sentences
