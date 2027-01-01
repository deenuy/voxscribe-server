"""How a run's result reaches the person (VOX-AGT-010).

    gated(app, text, receipts, key=)   the text as sentences the gate decided one by one, with the ids
                                       of their gate records. One it refuses ends the text with the
                                       policy's own line; a gate or a ledger that fails gives nothing
                                       but the fail-closed line, and no ids
    result(app, run)                   what GET /v1/runs/{id}/result returns. The first time is the
                                       delivery
    speak(app, run, tenant)            say it on the engine's own device, when the conversation that
                                       started the run is still open there
    take(app, run)                     the same words for a voice client, which says them (turns/run_lines.py)

A result is given once. The store decides who was first in one transaction. While the device has a
result to say, a client that asks is told it is not the first, so it does not say it too; if the
device could not say it after all, the client is sent the event again. Nothing here logs a sentence.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from voxscribe.session.ports import GATE_PASS

from app.local import cards, events
from app.local.agents import records as r
from app.local.agents.port import run_tracer
from app.local.agents.saved import SavedStates
from app.local.agents.state import StateUnreadable
from app.local.agents.store import AgentStore
from app.local.gate_records import record_clauses
from app.local.reply_chain import split_sentences
from app.local.voice.adapters.gate_policy import (
    CATEGORY_GATE_ERROR,
    CorePolicyGate,
    TurnGate,
    session_policy,
)
from app.local.voice.adapters.scope import scoped_pool
from app.local.voice.delegate_lane import STALE_RESULT_S, request_topic

log = logging.getLogger("app.local.agents.delivery")

SPOKEN_SENTENCES = 3
SPOKEN_CHARS = 700              # a page of a book has sentences that go on for a minute
MORE_IN_APP = "The rest is in the app."
READY_LINE = "What you asked for is done. The details are in the app."
STALE_LINE = "I have an older result for {topic}. It's in the app."
LEAD = "You asked: {request}."
LATE_LINE = "That's taking longer than I thought. The answer will be in the app."
CHANGE_WAITS = "I have a change ready for you. Ask me what's waiting, and I'll read it to you."
NO_MODEL_LINE = "I couldn't finish that. The model I need for it is not installed."
MAX_TOPIC_CHARS = 80
# What is given for a run with no result. Scripted, and gated like any other sentence.
ENDED_LINES = {r.FAILED: "I couldn't finish that.", r.CANCELLED: "That was cancelled."}


class _Desk:
    def __init__(self) -> None:
        self.deciding = asyncio.Lock()      # who gives a result: held for one lookup, never while speaking
        self.saying: dict[str, bool] = {}   # a run whose result the device has -> a client asked meanwhile
        self.answered: set[str] = set()     # runs whose result the turn that decided them will say


def _desk(app) -> _Desk:
    desk = getattr(app.state, "run_desk", None)
    if desk is None:
        desk = app.state.run_desk = _Desk()
    return desk


@dataclass(frozen=True)
class Sentence:
    text: str
    decision: str           # pass, or replace when it is the policy's line
    category: str


@dataclass(frozen=True)
class Given:
    sentences: list[Sentence]
    policy_version: str
    first: bool             # False: it had been given before, so nobody should say it again
    cards: tuple[cards.Card, ...] = ()      # the same answer for a screen, for as long as the run's working state is kept


async def gated(app, text: str, receipts: Sequence[str], *, key: str,
                user_text: str = "") -> tuple[list[Sentence], list[str]]:
    policy = session_policy(app)
    inner = CorePolicyGate(policy)
    gate, out = TurnGate(inner), []
    try:
        for sentence in split_sentences(text):
            verdict = gate.check(sentence, receipts, user_text=user_text)
            if verdict.decision == GATE_PASS:
                out.append(Sentence(sentence, "pass", "ok"))
                continue
            out.append(Sentence(verdict.replacement or inner.fail_closed_phrase, "replace", verdict.category))
            break
        last = out[-1] if out else Sentence("", "pass", "ok")
        ids = await record_clauses(scoped_pool(app), key, policy.stamp, gate.events, decision=last.decision,
                                   category=last.category)
    except Exception as exc:  # noqa: BLE001 - fail closed: what a model wrote is not given
        log.error("runs: gate or ledger failed, fail-closed line used error=%s", type(exc).__name__)
        return [Sentence(inner.fail_closed_phrase, "replace", CATEGORY_GATE_ERROR)], []
    return out, ids


def lead(run: r.Run) -> str:
    """The scripted line that names what a spoken result is about."""
    asked = " ".join(run.request.split()).rstrip(" .?!")
    if len(asked) > MAX_TOPIC_CHARS:
        asked = asked[:MAX_TOPIC_CHARS].rsplit(" ", 1)[0]
    return LEAD.format(request=asked)


def _text(run: r.Run) -> str:
    if run.state == r.FAILED and run.error_code == "model_not_installed":
        return NO_MODEL_LINE
    return ENDED_LINES.get(run.state) or run.result or ENDED_LINES[r.FAILED]


async def result(app, run: r.Run) -> Given:
    store = AgentStore.for_app(app)
    sentences, ids = await gated(app, _text(run), await store.write_receipts(run.id), key=f"run:{run.id}")
    desk = _desk(app)
    async with desk.deciding:
        if run.id in desk.saying:
            desk.saying[run.id], first = True, False
        else:
            first = await _given(app, store, run, sentences, ids)
    return Given(sentences, session_policy(app).stamp.policy_version, first, await _to_show(app, run, sentences))


async def _to_show(app, run: r.Run, sentences: list[Sentence]) -> tuple[cards.Card, ...]:
    """None when the run ended early, when the gate put a line of its own in the place of a sentence, or when the working
    state is gone. Each word from outside is put to the gate, as the sentences were."""
    if run.state not in (r.FINISHED, r.DELIVERED) or run.limit_hit or run.error_code or any(s.decision != "pass" for s in sentences):
        return ()
    try:
        state = await SavedStates(app.state.store.pool, lambda: _now(app)).load(run.id)
        may_say = cards.gate_of(app)
        return tuple(cards.checked(cards.read(c), may_say) for c in state.cards) if state is not None else ()
    except (StateUnreadable, ValueError):
        log.warning("runs: run=%s has no card that can be shown", run.id)
        return ()


async def _given(app, store: AgentStore, run: r.Run, sentences: list[Sentence], ids: list[str]) -> bool:
    if not ids:                 # the gate decided nothing: the result stays undelivered
        return False
    first = await store.deliver(run.id, [(i, s.decision) for i, s in zip(ids, sentences, strict=True)],
                                session_policy(app).stamp.policy_version)
    if first:
        try:
            run_tracer(app).span("delivery", "delivery", run_id=run.id, duration_ms=0, status="given",
                                 attributes={"clauses": len(ids)})
        except Exception as exc:  # noqa: BLE001 - tracing never changes a delivery
            log.warning("runs: span lost error=%s", type(exc).__name__)
    return first


# ── on the engine's own device ───────────────────────────────────────────────


def _open_here(app, run: r.Run) -> bool:
    """The conversation that started the run is still open on this device. With none open, the
    client's notification and the stored conversation have the result, and nothing is said."""
    host = getattr(app.state, "voice_host", None)
    return host is not None and run.session_id is not None and host.snapshot().get("meeting_id") == run.session_id


def _quiet_hours(app, now: datetime) -> bool:
    from app.local.voice.reminder_dialog import QUIET_DUE_NOTIFY, in_quiet_hours, quiet_hours_policy
    from app.local.voice.reminder_store import device_zone, zone

    window, policy = quiet_hours_policy(app)
    return policy == QUIET_DUE_NOTIFY and in_quiet_hours(
        window, now.astimezone(zone(device_zone(getattr(app.state, "settings", None)))))


@contextmanager
def answered_in_turn(app, run_id: str):
    """While a turn decides a run's proposal and waits for its end, the device leaves the result to it."""
    answered = _desk(app).answered
    answered.add(run_id)
    try:
        yield
    finally:
        answered.discard(run_id)


class _WhileOpen:
    """What the host is asked to say (host.Initiated). The host holds a line until a turn ends, and a
    session that closes meanwhile would have it said into an empty room: then there is no line."""

    def __init__(self, app, run: r.Run, tenant: str | None, line: str, neutral: str | None = READY_LINE) -> None:
        self._app, self._run, self._line, self._neutral = app, run, line, neutral
        self.item_id, self.tenant = run.id, tenant

    @property
    def line(self) -> str:
        return self._line if _open_here(self._app, self._run) else ""

    @property
    def neutral(self) -> str | None:
        return self._neutral if self.line else None


async def announce(app, run: r.Run, tenant: str | None) -> bool:
    """A proposal waits: say so in the open conversation that asked. Its words are said only when the
    person asks for them, so that a yes always answers a read-back that was heard."""
    if not _open_here(app, run) or _quiet_hours(app, _now(app)):
        return False
    return (await app.state.voice_host.speak_initiated(_WhileOpen(app, run, tenant, CHANGE_WAITS, None))).spoken


def _now(app) -> datetime:
    return (getattr(app.state, "clock", None) or (lambda: datetime.now(UTC)))()


def _spoken(sentences: list[str]) -> str:
    """The beginning of a result, short enough to listen to. The whole of it is on the screen."""
    line, more = " ".join(sentences[:SPOKEN_SENTENCES]), len(sentences) > SPOKEN_SENTENCES
    if len(line) > SPOKEN_CHARS:
        line, more = f"{line[:SPOKEN_CHARS].rsplit(' ', 1)[0].rstrip(' ,;:')}.", True
    return f"{line} {MORE_IN_APP}" if more else line


async def speak(app, run: r.Run, tenant: str | None) -> bool:
    """True when it was said. The host waits for a reply in progress and for a quiet room, and never
    speaks over a person (VoiceHost.speak_initiated); it puts the whole line to the gate once more."""
    now = _now(app)
    if run.id in _desk(app).answered or not _open_here(app, run) or _quiet_hours(app, now):
        return False
    store = AgentStore.for_app(app)
    line, sentences, ids = await _worded(app, store, run, now)
    if not ids:
        return False
    desk = _desk(app)
    async with desk.deciding:
        latest = await store.run(run.id)
        if latest is None or latest.delivered_at is not None or run.id in desk.saying:
            return False
        desk.saying[run.id] = False
    spoken = False
    try:
        said = await app.state.voice_host.speak_initiated(_WhileOpen(app, run, tenant, line))
        spoken = said.spoken
        if spoken:
            await _given(app, store, run, sentences, ids)
        log.info("runs: run=%s spoken=%s reason=%s", run.id, spoken, said.reason)
    finally:
        asked = desk.saying.pop(run.id)
        if asked and not spoken:
            events.publish("run.result", {"runId": run.id})
    return spoken


async def _worded(app, store: AgentStore, run: r.Run, now: datetime) -> tuple[str, list[Sentence], list[str]]:
    """(the line to say, the decided sentences that it is made of, their gate records). Without records there is nothing to say."""
    sentences, ids = await gated(app, _text(run), await store.write_receipts(run.id), key=f"run:{run.id}")
    line = _spoken([s.text for s in sentences])
    if run.state == r.FINISHED:
        intro, _ = await gated(app, lead(run), (), key=f"run:{run.id}")
        if intro and all(s.decision == "pass" for s in intro):
            line = f"{lead(run)} {line}"
        if run.finished_at and (now - run.finished_at).total_seconds() > STALE_RESULT_S:
            line = STALE_LINE.format(topic=request_topic(run.request)[:MAX_TOPIC_CHARS])
    return line, sentences, ids


def may_say(app, run: r.Run) -> bool:
    """Whether a client may say something about it now: no turn is about to tell it, and it is not the time to be quiet."""
    return run.id not in _desk(app).answered and not _quiet_hours(app, _now(app))


async def take(app, run: r.Run) -> list[Sentence]:
    """The words of a run that ended, for the voice client that says them now. They are given once: the store decides who was first, as for a
    screen that shows the result. Nothing when somebody else had them, or when the gate could not decide."""
    store = AgentStore.for_app(app)
    line, sentences, ids = await _worded(app, store, run, _now(app))
    desk = _desk(app)
    async with desk.deciding:
        if run.id in desk.saying or not await _given(app, store, run, sentences, ids):
            return []
    said, _ = await gated(app, line, await store.write_receipts(run.id), key=f"run:{run.id}")
    return said
