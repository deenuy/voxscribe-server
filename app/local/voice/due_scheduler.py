"""The due-item scheduler (PL46, TOOLS-CONNECTORS.md section 2.7): reminders and timers fire on
time, with or without a conversation open.

How it waits. One task for the engine. It asks each tenant's store for its earliest pending due
time and sleeps until the earliest of them, or until it is told a row changed (notify(): a
reminder set, a timer started, a cancel by voice or by DELETE /v1/reminders/{id}). There is no
polling interval. The clock is injected (SchedulerClock): the system one re-reads the wall
clock at least every MAX_SLEEP_S, so a machine that slept is not late by more than that.

How a row is never fired twice. A due row is taken by ReminderStore.claim_due(), one UPDATE
from pending to firing, so of two deliverers racing for it (two schedulers, a restart that
overlaps) only one gets it. It is marked fired (or missed) after the gate's decision and the
delivery attempt, not before (mark_delivered, from firing only).

Restarts (TC8). At start-up, rows left firing by an engine that stopped mid-delivery are pending
again; rows that came due before the start and within the missed window are delivered once, as
missed ("While I was off, ..."); older ones are marked missed and only listed.

Tenancy. Every tenant's rows are read and delivered inside that tenant's scope. An item is
spoken only on a device bound to its tenant (VoiceHost.speak_initiated); otherwise its tenant's
app is still sent the event and the line is owed to their next session. The scheduler never
creates a tenant's schema: with isolation on it reads only tenants whose schema this process has
already opened (a request or a bind did), and does a tenant's start-up recovery the first time
it sees them. Erase (DELETE /v1/data) holds the scheduler with erasing(): no pass runs and the
tenant's deliveries in flight are cancelled while their schema is dropped.

Delivering one item:

  1. The line for display and speech is put to the gate (no person's words in it). The event's
     `text` is the reminder's words when the gate passes them, else null (the app then shows a
     neutral line naming the time). A timer has no text.
  2. Inside quiet hours, by default (TC5): no sound, the notification only, and the line is
     spoken at the start of the next session. Otherwise the host says it: the chime, then the
     line through the gate (the neutral time line when the gate refuses the words), never over
     a person speaking, after the reply when a session is open.
     An item set from a voice client elsewhere is not said here: it is owed to that client.
  3. The event `reminder.due` goes to the tenant: {id, kind, text, dueAt, missed, spoken}.
  4. The row is marked fired or missed, with spoken and owed recorded.
  5. For a client's item, the event `reminder.line` {reminderId, sessionId} says that its line can
     be fetched (app/local/turns/due.py).

In the personal product all of it goes through the outbox (app/local/outbox/): the item is written down
first, and each way of telling before it is used. So a stop in between tells nothing twice, and an item
that nobody received stays open and is owed to the next conversation. `spoken` is true only when the
line was played to its end. The other products tell as they did before.

Logs carry ids, kinds, tenants (their keys), outcomes and counts, never a reminder's words.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.local import tenancy
from app.local.outbox import store as o
from app.local.tools.network import product_mode
from app.local.voice import due_lines
from app.local.voice import reminder_store as rs
from app.local.voice.reminder_dialog import QUIET_DUE_NOTIFY, in_quiet_hours, quiet_hours_policy

log = logging.getLogger("app.local.voice.due_scheduler")

EVENT_KIND = "reminder.due"
LINE_EVENT = "reminder.line"
MAX_SLEEP_S = 60.0
GREET_AFTER_S = 20.0
DEFAULT_MISSED_WINDOW = timedelta(hours=12)


class SchedulerClock(Protocol):
    def now(self) -> datetime:
        """Aware UTC now."""

    async def wait(self, changed: asyncio.Event, until: datetime | None) -> None:
        """Return when `changed` is set or the clock reaches `until` (never, for None)."""


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    async def wait(self, changed: asyncio.Event, until: datetime | None) -> None:
        timeout = MAX_SLEEP_S
        if until is not None:
            timeout = min(timeout, max(0.0, (until - self.now()).total_seconds()))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(changed.wait(), timeout)


class Speaker(Protocol):
    """What says a due line on the device: the voice host."""

    async def speak_initiated(self, u): ...

    def on_session_open(self, listener: Callable[[str | None], None]) -> None: ...


class AlsoDue(Protocol):
    """Something else that comes due by the clock (the morning brief, a calendar entry). Asked in each tenant's scope."""

    async def due(self) -> Callable[[], Awaitable[None]] | None:
        """The work when it is due now, taken in hand so that nobody else gets it."""

    async def next_at(self) -> datetime | None: ...

    async def greeting(self) -> tuple[str, str] | None:
        """(an id, a scripted sentence) owed to a conversation that opened, once."""

    async def not_heard(self, greeting_id: str) -> None: ...


class Clients(Protocol):
    """What knows which items were set from a voice client elsewhere."""

    async def session_of(self, item_id: str) -> str | None: ...


@dataclass(frozen=True)
class Delivery:
    item_id: str
    tenant: str | None
    spoken: bool
    owed: bool
    missed: bool
    reason: str
    payload: dict


def _name_of(work) -> str:
    """What a piece of work is called in the log: the module it comes from, such as checkins.schedule."""
    return ".".join((getattr(getattr(work, "func", work), "__module__", None) or "work").split(".")[-2:])


def _publish(kind: str, payload: dict) -> None:
    from app.local import events

    events.publish(kind, payload)


class DueScheduler:
    def __init__(self, app, *, clock: SchedulerClock | None = None,
                 speaker: Speaker | None = None, clients: Clients | None = None,
                 store: Callable[[], object] | None = None,
                 publish: Callable[[str, dict], None] | None = None,
                 missed_window: timedelta = DEFAULT_MISSED_WINDOW, also: AlsoDue | None = None) -> None:
        self._app = app
        self.also = also
        self.clock = clock or SystemClock()
        self.speaker = speaker
        self.clients = clients
        self._store = store or (lambda: rs.ReminderStore.for_voice(app))
        self._publish = publish or _publish
        self.missed_window = missed_window
        self._changed = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._deliveries: dict[asyncio.Task, str | None] = {}     # task -> tenant
        self._pass = asyncio.Lock()                 # one pass at a time; erase holds it
        self._recovered: set[str | None] = set()    # tenants whose start-up recovery ran
        self.delivered: deque[Delivery] = deque(maxlen=256)   # recent deliveries, newest last
        self.started_at: datetime | None = None
        if speaker is not None:
            speaker.on_session_open(self._session_opened)

    # ── lifecycle ──

    def start(self) -> asyncio.Task:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run(), name="due-scheduler",
                                             context=contextvars.Context())
        return self._task

    async def stop(self) -> None:
        tasks = [t for t in (self._task, *self._deliveries) if t is not None and not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._task = None

    def notify(self) -> None:
        """A row changed: re-plan the next wake."""
        self._changed.set()

    # ── the heartbeat, and work that comes round (app/local/heartbeat/). Neither is there in every engine. ──

    @property
    def _beat(self):
        return getattr(getattr(self._app, "state", None), "beat", None)

    def _fired(self, name: str) -> None:
        if self._beat is not None:
            self._beat.fired(name)

    def _failed(self, name: str, exc: BaseException) -> None:
        if self._beat is not None:
            self._beat.failed(name, exc)

    async def _periodic(self, question: str, *args):
        """fire(now) or next_at() of the work that comes round. Its trouble never keeps a reminder waiting."""
        periodic = getattr(getattr(self._app, "state", None), "periodic", None)
        if periodic is None:
            return None
        try:
            return await getattr(periodic, question)(*args)
        except Exception as exc:
            log.exception("due scheduler: the work that comes round was not %s", question)
            self._failed("periodic", exc)
            return None

    async def run(self) -> None:
        self.started_at = self.clock.now()
        log.info("due scheduler: started")
        while True:
            self._changed.clear()
            try:
                async with self._pass:
                    await self.recover(self.started_at)
                    await self.fire_due(self.clock.now())
                    until = await self.next_due()
                await self._periodic("fire", self.clock.now())     # the engine's own work, and nobody's: beside what the people have due
                own = await self._periodic("next_at")
                until = min((at for at in (until, own) if at is not None), default=None)
                if self._beat is not None:
                    await self._beat.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("due scheduler: a pass failed; trying again at the next change")
                self._failed("scheduler", exc)
                until = None
            await self.clock.wait(self._changed, until)

    @asynccontextmanager
    async def erasing(self, tenant: str | None):
        """Hold the scheduler while `tenant`'s data is erased: no pass runs, and the tenant's
        deliveries in flight are cancelled and waited out, so nothing of theirs is written (or
        their schema made again) after the erase. Their recovery runs again if they come back."""
        async with self._pass:
            mine = [t for t, owner in self._deliveries.items() if owner == tenant]
            for task in mine:
                task.cancel()
            await asyncio.gather(*mine, return_exceptions=True)
            self._recovered.discard(tenant)
            yield

    async def settle(self) -> None:
        """Wait for deliveries in flight (tests and shutdown)."""
        while self._deliveries:
            pending = list(self._deliveries)
            await asyncio.gather(*pending, return_exceptions=True)
            for task in pending:
                self._deliveries.pop(task, None)

    # ── the outbox ──

    def _outbox(self) -> o.Outbox | None:
        """None in the products that keep their own way of telling."""
        return o.Outbox.for_app(self._app) if product_mode(self._app) == "personal" else None

    async def _lapse(self, now: datetime) -> None:
        outbox = self._outbox()
        if outbox is None:
            return
        try:
            await outbox.lapse(now)
        except Exception:
            log.exception("due scheduler: the outbox was not looked through")

    # ── tenants ──

    async def _tenants(self) -> list[str | None]:
        """The tenants to read: the one shared scope with isolation off; with it on, the tenants
        whose schema exists and this process has opened (never one it would have to create)."""
        pool = getattr(getattr(self._app.state, "store", None), "pool", None)
        if pool is None or not getattr(pool, "enforced", False):
            return [None]
        provisioner = pool.provisioner
        ready = getattr(provisioner, "_ready", None)
        known = list(await provisioner.known_tenants())
        return [t for t in known if ready is None or t in ready]

    @staticmethod
    def _scope(tenant: str | None):
        return tenancy.tenant_scope(tenant) if tenant else contextlib.nullcontext()

    # ── one pass ──

    async def recover(self, started_at: datetime) -> None:
        """Start-up, once per tenant: release stale claims, mark rows older than the window
        missed, deliver the rest that came due before the start, once, as missed."""
        for tenant in await self._tenants():
            if tenant in self._recovered:
                continue
            self._recovered.add(tenant)
            with self._scope(tenant):
                store = self._store()
                released = await store.release_stale_claims()
                expired = await store.expire_missed(started_at - self.missed_window)
                due = await store.claim_due(started_at)
            if released or expired or due:
                log.info("due scheduler: start-up tenant=%s released=%d expired=%d missed=%d",
                         tenant, released, expired, len(due))
            for item in due:
                self._spawn(item, tenant, missed=True)

    async def fire_due(self, now: datetime) -> int:
        count = 0
        for tenant in await self._tenants():
            with self._scope(tenant):
                due = await self._store().claim_due(now)
            for item in due:
                self._spawn(item, tenant, missed=False)
            count += len(due)
            with self._scope(tenant):
                await self._lapse(now)
                wanted = await self._ask_also("due")
            for work in wanted:
                self._track(asyncio.create_task(self._do(work, tenant), name="due-work",
                                                context=contextvars.Context()), tenant)
        return count

    async def next_reminder(self) -> datetime | None:
        """The earliest reminder or timer of the person in scope."""
        return await self._store().next_due_at()

    async def next_due(self) -> datetime | None:
        times = []
        for tenant in await self._tenants():
            with self._scope(tenant):
                times.append(await self._store().next_due_at())
                times += await self._ask_also("next_at")
        times = [at for at in times if at is not None]
        return min(times) if times else None

    async def _ask_also(self, question: str) -> list:
        """The answers of the others that come due: the one it was given, and those in app.state.also_due.
        The trouble of one never keeps a reminder, or another one, waiting."""
        found = []
        for other in (self.also, *getattr(self._app.state, "also_due", ())):
            try:
                answer = await getattr(other, question)() if other is not None else None
            except Exception:
                log.exception("due scheduler: %s not answered", question)
            else:
                if answer is not None:
                    found.append(answer)
        return found

    async def _do(self, work: Callable[[], Awaitable[None]], tenant: str | None) -> None:
        name = _name_of(work)
        self._fired(name)
        with self._scope(tenant):
            try:
                await work()
            except Exception as exc:
                log.exception("due scheduler: scheduled work failed")
                self._failed(name, exc)

    def _spawn(self, item: rs.Item, tenant: str | None, *, missed: bool) -> None:
        self._fired(item.kind)
        self._track(asyncio.create_task(self._deliver(item, tenant, missed=missed),
                                        name="due-delivery", context=contextvars.Context()),
                    tenant)

    def _track(self, task: asyncio.Task, tenant: str | None) -> None:
        self._deliveries[task] = tenant
        task.add_done_callback(lambda t: self._deliveries.pop(t, None))

    # ── one item ──

    def _gate(self):
        host = self.speaker
        gate = getattr(getattr(host, "ports", None), "gate", None)
        if gate is None:
            from app.local.voice.adapters.gate_policy import CorePolicyGate, session_policy

            gate = CorePolicyGate(session_policy(self._app))
        return gate

    def _passes(self, line: str) -> bool:
        from voxscribe.session.ports import GATE_PASS

        try:
            return self._gate().check(line, (), user_text="").decision == GATE_PASS
        except Exception:  # noqa: BLE001 - fail closed: nothing of the item's words is shown
            return False

    async def _deliver(self, item: rs.Item, tenant: str | None, *, missed: bool) -> None:
        with self._scope(tenant):
            now = self.clock.now()
            how = due_lines.MISSED if missed else due_lines.DUE
            line = due_lines.line(item, now=now, how=how)
            neutral = (due_lines.neutral(item, now=now, how=how)
                       if item.kind == rs.KIND_REMINDER else None)
            shown = item.subject if item.subject and self._passes(line) else None
            window, policy = quiet_hours_policy(self._app)
            quiet = policy == QUIET_DUE_NOTIFY and in_quiet_hours(window, now.astimezone(item.tz))
            outbox, notice = self._outbox(), None
            if outbox is not None:
                notice, _new = await outbox.put(
                    key=f"{o.REMINDER}:{item.id}", kind=item.kind, ref=item.id, text=shown, now=now,
                    about_at=item.fire_at, until_at=max(now, item.fire_at) + self.missed_window)
            spoken, owed, reason = False, notice is not None, "no_voice"
            client_session = None
            if quiet:
                owed, reason = True, "quiet_hours"
            elif self.clients is not None \
                    and (client_session := await self.clients.session_of(item.id)) is not None:
                owed, reason = True, "client"
                if notice is not None:
                    await outbox.begin(notice.id, o.VOICE, now)
            elif self.speaker is not None:
                spoken, owed, reason = await self._speak(item.id, tenant, line, neutral, notice)
            payload = {"id": item.id, "kind": item.kind, "text": shown, "dueAt": item.due_at,
                       "missed": missed, "spoken": spoken}
            if notice is None or await outbox.begin(notice.id, o.LIST, now):
                self._tell(EVENT_KIND, payload, item.id)
            try:
                await self._store().mark_delivered(item.id, at=self.clock.now(),
                                                   spoken=spoken, owed=owed, missed=missed)
            except Exception:
                log.exception("due scheduler: row not marked delivered id=%s", item.id)
            else:
                if client_session is not None:      # after the row, so a fetch finds it owed
                    self._tell(LINE_EVENT, {"reminderId": item.id,
                                            "sessionId": client_session}, item.id)
                if notice is not None:              # after the row too: a banner that is seen settles it
                    await outbox.ask_banner(notice, now, quiet=quiet)
        self.delivered.append(Delivery(item.id, tenant, spoken, owed, missed, reason, payload))
        log.info("due scheduler: delivered id=%s kind=%s tenant=%s missed=%s spoken=%s owed=%s"
                 " reason=%s", item.id, item.kind, tenant, missed, spoken, owed, reason)

    async def _speak(self, item_id: str, tenant: str | None, line: str, neutral: str | None,
                     notice: o.Notice | None) -> tuple[bool, bool, str]:
        """(played to its end, still owed, why). A line that went out before a stop, with nobody to say
        how far it got, is not said again: it is on the screen."""
        from app.local.voice.host import Initiated

        outbox = self._outbox()
        if notice is not None and not await outbox.give(notice.id, self.clock.now()):
            return False, False, "unknown"
        try:
            result = await self.speaker.speak_initiated(Initiated(item_id, tenant, line, neutral))
            cut = notice is not None and result.spoken and not getattr(result, "whole", True)
            if cut:
                spoken, owed, reason = False, True, "interrupted"
            elif result.spoken:
                spoken, owed, reason = True, False, getattr(result, "reason", "spoken")
            else:
                spoken, owed, reason = False, result.owed, result.reason
        except Exception:
            log.exception("due scheduler: speaking failed id=%s", item_id)
            spoken, owed, reason = False, True, "failed"
        if notice is not None:
            await outbox.receipt(notice.id, o.VOICE, o.SAID if spoken else o.REFUSED, self.clock.now(),
                                 reason=None if spoken else reason)
        return spoken, owed, reason

    def _tell(self, kind: str, payload: dict, item_id: str) -> None:
        try:
            self._publish(kind, payload)
        except Exception:
            log.exception("due scheduler: event %s not published id=%s", kind, item_id)

    # ── owed lines, at the next session ──

    def _session_opened(self, tenant: str | None) -> None:
        """A session opened (the host calls this from inside it): the lines owed to its tenant
        are handed to the host, which says them at the end of the session's first reply."""
        self._track(asyncio.get_running_loop().create_task(
            self._speak_owed(tenant), name="due-owed", context=contextvars.Context()), tenant)

    async def _speak_owed(self, tenant: str | None) -> None:
        with self._scope(tenant):
            now = self.clock.now()
            store = self._store()
            try:
                owed = await store.claim_owed(now - self.missed_window)
            except Exception:
                log.exception("due scheduler: owed lines not read tenant=%s", tenant)
                return
            for item in owed:
                line = due_lines.line(item, now=now, how=due_lines.OWED)
                neutral = (due_lines.neutral(item, now=now, how=due_lines.OWED)
                           if item.kind == rs.KIND_REMINDER else None)
                outbox = self._outbox()
                notice = await outbox.about(item.kind, item.id) if outbox is not None else None
                spoken, _owed, _why = await self._speak(item.id, tenant, line, neutral, notice)
                if spoken:
                    await store.mark_spoken(item.id)
                log.info("due scheduler: owed line id=%s tenant=%s", item.id, tenant)
        await self._greet(tenant)

    async def _greet(self, tenant: str | None) -> None:
        """After a while, if the conversation is still open: a person who opened it to ask for the
        very thing has heard it by then, and nothing is owed."""
        from app.local.voice.host import WakeState

        if self.also is None:
            return
        await asyncio.sleep(GREET_AFTER_S)
        if getattr(self.speaker, "state", None) != WakeState.LISTENING:
            return
        with self._scope(tenant):
            try:
                greeting = await self.also.greeting()
                if greeting is None:
                    return
                outbox = self._outbox()
                notice = await outbox.about(o.BRIEF, greeting[0]) if outbox is not None else None
                spoken, _owed, _why = await self._speak(greeting[0], tenant, greeting[1], None, notice)
                if not spoken:
                    await self.also.not_heard(greeting[0])
            except Exception:
                log.exception("due scheduler: greeting failed")
