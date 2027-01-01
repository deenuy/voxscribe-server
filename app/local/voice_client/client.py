"""One voice client: what state it is in, what the app may ask of it, and its start and stop.

`status` is one word for the whole, always the truth about this machine:

  starting             the recognizer and the voice are loading, or the microphone is opening
  off                  ready, and not listening: the person has the wake phrase turned off
  ready                the microphone is open and the wake phrase is listened for
  listening            a conversation is open
  no_microphone        no input device, or it cannot be opened; looked for again every few seconds
  no_speaker           the same for the output device
  no_sound             the microphone is open and delivers nothing (switched off, or not allowed)
  engine_unreachable   it hears the person, and the engine does not answer: a turn is answered
                       with the one scripted line that says so
  engine_refused       the engine answers and refuses the token or the person
  no_voice             the Caramel voice cannot speak here. Nothing listens: no other voice is used
  failed               something else could not be loaded

Every change is sent to the app as {"event": "state", "status": ..., "wake": {...}}, where `wake`
has the fields of the engine's GET /v1/wake/state. Captions and replies of the running
conversation are sent as the engine's own events (wake.transcript, wake.reply), and what is dictated
into a field as `dictation` (dictation.py). They go to the app over a pipe and are never logged.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable

from app.local.voice.host import (
    NO_MICROPHONE,
    NO_SOUND,
    DeviceUnavailable,
    SessionInProgressError,
    VoiceConfig,
    VoicePorts,
)
from app.local.voice_client import around as mac
from app.local.voice_client.dictation import CANCELLED, CONVERSATION, Dictation
from app.local.voice_client.host import ClientHost, ClientScope
from app.local.voice_client.link import REFUSED, UNREACHABLE, EngineLink, end_task
from app.local.voice_client.ports import VoiceUnavailable

log = logging.getLogger("app.local.voice_client")

STARTING = "starting"
OFF = "off"
READY = "ready"
LISTENING = "listening"
ENGINE_UNREACHABLE = "engine_unreachable"
ENGINE_REFUSED = "engine_refused"
VOICE_UNAVAILABLE = "no_voice"
FAILED = "failed"

ARM_WAIT_S = 3.0                # how long an arm waits for the microphone, to answer truthfully
ARM_POLL_S = 0.02
HELD_POLL_S = 0.25
PROFILE_EVERY_S = 3.0           # a voice that was just chosen speaks in the next conversation
_FATAL = (VOICE_UNAVAILABLE, FAILED)


class CommandRefused(Exception):
    """A command that cannot be done now. `code` is one the app has words for."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class VoiceClient:
    def __init__(self, link: EngineLink, emit: Callable[[dict], None], *, config: VoiceConfig,
                 build: Callable[[], VoicePorts], around: mac.Around | None = None,
                 watchdog: Callable[[VoicePorts, Callable], object] | None = None) -> None:
        self._link = link
        self._emit = emit
        self._config = config
        self._build = build
        self._make_watchdog = watchdog
        self._around = around or mac.Unknown()
        self._asleep = False
        self._scope = ClientScope()
        self.host: ClientHost | None = None
        self._dictation: Dictation | None = None
        self._watchdog = None
        self._tasks: list[asyncio.Task] = []
        self._due: set[asyncio.Task] = set()        # due lines waiting to be said
        self._wanted: bool | None = None    # armed or off, as last asked; None: never asked
        self._loading = STARTING            # STARTING, a fatal status, or "" once loaded
        self._wake = {"state": "off"}       # the host's last word about the microphone
        self._sent: dict | None = None
        link.on_change(lambda _state: self._changed())

    # ------------------------------------------------------------------ state

    @property
    def status(self) -> str:
        if self._loading:
            return self._loading
        state = self._wake["state"]
        if state == "listening":
            return LISTENING
        if state == "error":
            return self._wake.get("problem") or FAILED
        if state == "off":
            return STARTING if self._wanted else OFF
        return {UNREACHABLE: ENGINE_UNREACHABLE, REFUSED: ENGINE_REFUSED}.get(
            self._link.state, READY)

    def wake_state(self) -> dict:
        """The wake state as the app's screens know it, for this machine."""
        status = self.status
        state = "error" if status in _FATAL else self._wake["state"]
        return {
            "state": state,
            "model": self._wake.get("model"),
            "phrase": self._config.wake_phrase,
            "trigger": self._config.trigger_phrase,
            "meeting_id": self._wake.get("meeting_id"),
            "bound_to_caller": self._wanted is not None,
            "muted": self.host.muted if self.host is not None else False,
            "problem": None if status in (OFF, READY, LISTENING) else status,
        }

    def _changed(self) -> None:
        message = {"event": "state", "status": self.status, "wake": self.wake_state()}
        if message == self._sent:
            return
        if self._sent is None or message["status"] != self._sent["status"]:
            log.info("client: %s", message["status"])
        self._sent = message
        self._emit(message)

    def _publish(self, kind: str, data: dict) -> None:
        if kind == "wake_state":
            self._wake = dict(data)
            self._changed()
        elif kind != "capture_health":      # what it means for the person is in the wake state
            self._emit({"event": kind, "data": data})

    # ------------------------------------------------------------------ may it speak by itself

    def why_silent(self) -> str | None:
        """The reason against saying something unasked now, as a code (around.py); None: it may (VOX-JDG-003). It is
        about this moment, so it is asked again right before the line."""
        status = self.status
        if status == LISTENING:
            return mac.MUTED if self.host is not None and self.host.muted else mac.IN_CONVERSATION
        if status == OFF:
            return mac.OFF
        if status in (NO_MICROPHONE, NO_SOUND):
            return mac.NO_MICROPHONE
        if status != READY:
            return mac.NOT_READY
        if self.host is not None and self.host.held.active:
            return mac.PERSON_SPEAKING              # into a field
        return mac.ASLEEP if self._asleep else mac.why_not(self._around)

    async def _may_speak(self, _args: dict) -> dict:
        reason = self.why_silent()
        return {"may": reason is None, "reason": reason}

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Load everything a first turn needs, then listen if the app has asked for it. Loading is
        done once: a voice that cannot load is reported, never replaced."""
        self._changed()
        self._tasks.append(asyncio.create_task(self._link.watch(), name="engine-watch"))
        self._tasks.append(asyncio.create_task(self._keep_profile(), name="engine-profile"))
        try:
            ports = await asyncio.to_thread(self._build)
            await ports.talker.warm()
            wait_ready = getattr(ports.talker, "wait_ready", None)
            if wait_ready is not None and not await wait_ready():
                raise VoiceUnavailable(ports.talker.status.reason)
        except VoiceUnavailable as exc:
            log.error("client: the Caramel voice cannot speak here: %s", exc)
            self._loading = VOICE_UNAVAILABLE
            self._changed()
            return
        except Exception:
            log.exception("client: could not load")
            self._loading = FAILED
            self._changed()
            return
        self.host = ClientHost(self._config, ports, publish=self._publish, scope=self._scope, report=self._told)
        self._dictation = Dictation(self.host, lambda data: self._emit({"event": "dictation", "data": data}))
        if self._make_watchdog is not None:
            self._watchdog = self._make_watchdog(ports, self.host.on_capture_health)
            self._watchdog.start()
        self._tasks.append(asyncio.create_task(self._follow_engine(), name="engine-events"))
        self._loading = ""
        self._wake = {k: getattr(v, "value", v) for k, v in self.host.snapshot().items()}
        self._wake["model"] = ports.wake.model_name
        self.host.start()
        if self._wanted:
            self.host.arm()
        self._changed()

    async def _keep_profile(self) -> None:
        while True:
            found = await self._link.assistant_profile()
            if found is not None:
                self._scope.take(found)
            await asyncio.sleep(PROFILE_EVERY_S)

    async def _follow_engine(self) -> None:
        async for kind, data in self._link.events():
            if kind == "reminder.line":
                self._in_background(self._say_due, data.get("reminderId"))
            elif kind == "notification.line":
                self._in_background(self._say_notice, data.get("notificationId"))
            elif kind in ("run.result", "run.state"):
                self.host.runs.happened(data.get("runId"))

    def _in_background(self, say, ref) -> None:
        if isinstance(ref, str) and ref:
            task = asyncio.create_task(say(ref), name="due-line")
            self._due.add(task)
            task.add_done_callback(self._due.discard)

    async def _say_notice(self, notification_id: str) -> None:
        """The engine asks whether something may be said now. The answer is a receipt with a code, or the line."""
        try:
            reason = await self.host.say_notice(notification_id, self.why_silent)
        except Exception:
            log.exception("client: a line about the calendar failed")
            reason = "failed"
        log.info("client: something in the calendar, reason=%s", reason)
        if reason is not None:
            self._told(notification_id, "refused", reason)

    async def _say_due(self, reminder_id: str) -> None:
        try:
            while self.host.held.active:            # it would be written into the field; the hold ends by itself
                await asyncio.sleep(HELD_POLL_S)
            said = await self.host.say_due(reminder_id)
        except Exception:
            log.exception("client: a due line failed")
        else:
            log.info("client: a reminder or timer is due, said=%s", said)

    def _told(self, notification: str, state: str, reason: str | None) -> None:
        """Tell the engine what became of a line, without holding the voice up."""
        task = asyncio.create_task(self._link.report(notification, state, reason), name="receipt")
        self._due.add(task)
        task.add_done_callback(self._due.discard)

    async def stop(self) -> None:
        for task in (*self._tasks, *self._due):
            await end_task(task)
        if self._dictation is not None:
            await self._dictation.end(CANCELLED)
        if self.host is not None:
            await self.host.end_session(wait_s=0.5)
            await self.host.runs.stop()
            await self.host.stop()
            if self._watchdog is not None:
                await self._watchdog.stop()
            with contextlib.suppress(Exception):
                await self.host.ports.audio_in.stop()
            close = getattr(self.host.ports.talker, "close", None)
            if close is not None:
                close()
        await self._link.close()

    # ------------------------------------------------------------------ the app's commands

    async def command(self, name: str, args: dict) -> dict:
        """Do one command and answer it. Raises CommandRefused."""
        handler = {"state": self._state, "arm": self._arm, "disarm": self._disarm,
                   "start": self._start, "stop": self._stop, "mute": self._mute,
                   "power": self._power, "identity": self._identity, "may_speak": self._may_speak,
                   "dictate_start": self._dictate_start, "dictate_stop": self._dictate_stop,
                   "dictate_cancel": self._dictate_cancel}.get(name)
        if handler is None:
            raise CommandRefused("unknown_command")
        return await handler(args)

    async def _state(self, _args: dict) -> dict:
        return self.wake_state()

    async def _arm(self, _args: dict) -> dict:
        self._wanted = True
        changed = self.host.arm() if self.host is not None else False
        until = time.monotonic() + ARM_WAIT_S
        while changed and self._wake["state"] == "off" and time.monotonic() < until:
            await asyncio.sleep(ARM_POLL_S)
        self._changed()
        return {"state": self.wake_state()["state"], "changed": changed}

    async def _disarm(self, _args: dict) -> dict:
        self._wanted = False
        changed = self.host.disarm() if self.host is not None else False
        self._changed()
        return {"state": self.wake_state()["state"], "changed": changed}

    def _loaded(self) -> ClientHost:
        if self.host is None:
            raise CommandRefused(self.status)
        return self.host

    async def _start(self, _args: dict) -> dict:
        host = self._loaded()
        await self._dictation.end(CONVERSATION)      # the conversation comes first
        try:
            session = await host.start_now()
        except SessionInProgressError as exc:
            raise CommandRefused(exc.code) from None
        except DeviceUnavailable as exc:
            raise CommandRefused(exc.problem) from None
        self._wake = self._wake | {"state": host.state.value, "meeting_id": session}
        self._changed()
        return {"started": True, "state": host.state.value, "meeting_id": session}

    async def _stop(self, _args: dict) -> dict:
        stopped = await self.host.end_session() if self.host is not None else False
        return {"stopped": stopped, "state": self.wake_state()["state"]}

    async def _mute(self, args: dict) -> dict:
        muted = self.host.set_muted(args.get("muted") is True) if self.host is not None else False
        self._changed()
        return {"muted": muted, "state": self.wake_state()["state"]}

    async def _dictate_start(self, args: dict) -> dict:
        """The person dictates into a field of the app (dictation.py). `ref` comes back as `id` with every message about it."""
        ref = args.get("ref")
        if not isinstance(ref, str) or not 0 < len(ref) <= 64:
            raise CommandRefused("invalid_request")
        host = self._loaded()
        if host.in_conversation:
            raise CommandRefused("conversation_open")
        try:
            await self._dictation.start(ref)
        except DeviceUnavailable as exc:
            raise CommandRefused(exc.problem) from None
        return {"started": True}

    async def _dictate_stop(self, _args: dict) -> dict:
        if self._dictation is not None:
            self._dictation.stop()
        return {"ok": True}

    async def _dictate_cancel(self, _args: dict) -> dict:
        if self._dictation is not None:
            await self._dictation.end(CANCELLED)
        return {"ok": True}

    async def _power(self, args: dict) -> dict:
        event = args.get("event")
        if event not in ("sleep", "wake", "lock", "unlock"):
            raise CommandRefused("invalid_request")
        self._asleep = event == "sleep" or self._asleep and event == "lock"
        if event in ("sleep", "lock") and self._dictation is not None:
            await self._dictation.end(CANCELLED)     # nobody can see any more that it listens
        if event == "wake":
            await self._link.reconnect()
        if self._watchdog is not None:
            self._watchdog.on_power(event)
        return {"event": event, "handled": self._watchdog is not None}

    async def _identity(self, args: dict) -> dict:
        token = args.get("token")
        self._link.set_identity(token if isinstance(token, str) else None)
        await self._link.check()
        return {"ok": True}
