"""The engine as the voice client sees it: an address, a token, and one reply at a time.

The address must be https. Plain http is accepted only for a loopback address, because the token
and the person's words would cross the network unencrypted. Neither the address nor the token is
ever logged, and no error raised here carries them.

`turn()` asks for one reply (POST /v1/voice/turns) and yields it as the engine sends it: Began, a
Sentence for each sentence the engine's gate has decided, then Done. An engine that answers with
one JSON object instead of a stream gives the same events. Anything that stops the reply short is
an EngineUnavailable. While a reply is awaited the engine is asked every few seconds whether it is
there, so a slow answer is waited for and a dead engine is not.

A turn is never stored to be sent later. Within the turn two things are tried again: opening the
connection, for a few seconds, because a laptop that has just woken has no network yet; and, once,
a request whose connection broke before any of the reply came. The turn's id makes that safe: the
engine answers a turn it has finished as it did, and does not run it twice. With an engine that keeps
turns (`keeps`) a reply goes on across a connection that is gone for up to a minute (lost.py).

`events()` is the engine's event stream, for what the engine starts by itself: a reminder or timer set
from here that has come due (`due_line()`, VOX-TLS-008), and something in the calendar (`notice_line()`,
VOX-JDG). `report()` says afterwards whether the line was played to its end.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import httpx

from app.local.voice_client.lost import QUIET_S, Lost, Seen, across

log = logging.getLogger("app.local.voice_client.link")

URL_ENV = "VOXSCRIBE_ENGINE_URL"
TOKEN_ENV = "VOXSCRIBE_ENGINE_TOKEN"

CHECK_PATH = "/v1/wake/profile"         # small, and it checks the token
TURN_PATH = "/v1/voice/turns"
HEARD_PATH = "/v1/voice/turns/{id}/heard"
DRAFT_PATH = "/v1/voice/drafts"
TAKE_BACK_PATH = "/v1/voice/turns/{id}/take-back"
STOP_PATH = "/v1/voice/turns/{id}/stop"
TURN_HEADER = "X-Voice-Turn"           # the turn's id on the engine
SESSION_HEADER = "X-Voice-Session"      # the conversation's id, before the first sentence
PROFILE_PATH = "/v1/assistant/profile"
EVENTS_PATH = "/v1/events"
DUE_LINE_PATH = "/v1/reminders/{id}/line"
RECEIPT_PATH = "/v1/notifications/{id}/receipts"
NOTICE_LINE_PATH = "/v1/notifications/{id}/line"
RUN_PATH = "/v1/runs/{id}"
RUN_LINE_PATH = "/v1/runs/{id}/line"

CONNECT_TIMEOUT_S = 3.0
CHECK_TIMEOUT_S = 3.0
CONNECT_WAIT_S = 5.0            # how long a turn waits for a network that is coming back
CONNECT_RETRY_S = 0.4
SLOW_CHECK_S = 4.0              # nothing from the engine for this long: ask whether it is there
REPLY_LIMIT_S = 60.0            # the longest wait for the next sentence of a reply
CHECK_EVERY_S = 15.0
CHECK_AGAIN_S = 5.0             # while the engine does not answer
LOOK_EVERY_S = 1.0              # the same in the first minute, and while a reply is owed
LOOK_S = 2.0
KEEPALIVE_S = 20.0
REPORT_FOR_S = 110.0            # how long a receipt is kept for an engine that does not answer (it waits two minutes)
REPORT_AGAIN_S = 2.0
TAKE_BACK_S = 5.0               # the engine waits until it knows who answers (turns/taken_back.py)
LAST_LOOK_S = 12.0              # the engine reads the calendar once more before it gives a line about it
EVENTS_SILENCE_S = 45.0         # the event stream sends a comment every 15 s; past this it is dead

# Whether the engine answers.
UNKNOWN = "unknown"
REACHABLE = "reachable"
UNREACHABLE = "unreachable"
REFUSED = "refused"             # it answers, and refuses the token or the person

SPOKEN_DECISIONS = ("pass", "replace")


class EngineSettingsError(ValueError):
    """The address or the token cannot be used. The message is for a person and holds neither."""


class EngineUnavailable(RuntimeError):
    """No reply, or not all of one. `reason` is a code, never a message from the engine."""

    def __init__(self, reason: str, *, nothing_sent: bool = False, lost: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.lost = lost                        # the connection, or what stands before the engine: the same turn can be asked for again
        self.nothing_sent = nothing_sent        # certain: none of the turn reached the engine, so it did nothing


@dataclass(frozen=True)
class EngineAddress:
    base_url: str = field(repr=False)
    token: str = field(repr=False)


@dataclass(frozen=True)
class Began:
    """The engine took the turn. Known before the reply, so a reply that is interrupted stays in
    its conversation."""

    session_id: str
    turn_id: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Sentence:
    text: str
    decision: str


@dataclass(frozen=True)
class Shown:
    """What the answer looks like and who gives it, for the app that shows the conversation. This program does not read it."""

    look: dict


@dataclass(frozen=True)
class WorkBegun:
    """Background work that this turn handed on, told before its first words: a reply that is interrupted never gets to Done."""

    run: str


@dataclass(frozen=True)
class Done:
    session_id: str | None = None
    end_session: bool = False
    route: str = ""
    told: tuple[str, ...] = ()              # notifications whose lines are in this reply
    run: str | None = None                  # background work that this turn began: its answer comes later


class Line(str):
    """Words the engine wants said by itself, and the notification to report on once they were. `listen`:
    the person allowed the microphone to listen for an answer after it."""

    notification: str | None
    listen: bool

    def __new__(cls, text: str, notification: str | None = None, *, listen: bool = False) -> Line:
        line = super().__new__(cls, text)
        line.notification, line.listen = notification, listen
        return line


async def end_task(task: asyncio.Task) -> None:
    """Cancel `task` until it has ended. Once is not always enough: a cancel that lands while the
    HTTP library is opening or closing a connection can come out as a connection error, and a loop
    that treats that as "try again later" would go on for ever."""
    while not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=0.2)
    if not task.cancelled():
        task.exception()                    # looked at, so it is not reported as forgotten


async def apart(awaitable):
    """`await awaitable` in a task of its own, so that a cancel always reaches the caller as one."""
    task = asyncio.ensure_future(awaitable)
    try:
        await asyncio.wait({task})
        return task.result()
    finally:
        await end_task(task)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_address(env: Mapping[str, str]) -> EngineAddress:
    """The engine from the environment. Raises EngineSettingsError with a plain sentence."""
    raw, token = env.get(URL_ENV, "").strip(), env.get(TOKEN_ENV, "").strip()
    if not raw or not token:
        raise EngineSettingsError(f"{URL_ENV} and {TOKEN_ENV} must both be set")
    try:
        url = urlsplit(raw)
        host, port = url.hostname or "", url.port
    except ValueError:
        raise EngineSettingsError(f"{URL_ENV} is not a valid address") from None
    if url.scheme not in ("https", "http") or not host:
        raise EngineSettingsError(f"{URL_ENV} must be an https address")
    if url.scheme == "http" and not _is_loopback(host):
        raise EngineSettingsError(f"{URL_ENV} must use https: the token would cross the network "
                                  "unencrypted over http")
    if url.username or url.password or url.query or url.fragment or url.path not in ("", "/"):
        raise EngineSettingsError(f"{URL_ENV} must be the address only")
    if not (token.isascii() and token.isprintable()):
        raise EngineSettingsError(f"{TOKEN_ENV} holds characters a header cannot carry")
    shown = f"[{host}]" if ":" in host else host
    return EngineAddress(f"{url.scheme}://{shown}{f':{port}' if port else ''}", token)


class EngineLink:
    def __init__(self, address: EngineAddress, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._address = address
        self._transport = transport
        self._http = self._client()
        self._identity: str | None = None
        self._listeners: list[Callable[[str], None]] = []
        self.state = UNKNOWN
        self.keeps = False          # the engine runs a turn that is sent again once (GET /v1/wake/profile)
        self._gone_at = 0.0
        self._leaving: set[asyncio.Task] = set()

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._address.base_url, transport=self._transport,
            timeout=httpx.Timeout(CHECK_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
            limits=httpx.Limits(keepalive_expiry=KEEPALIVE_S),
            # No proxy from the environment and no redirect: the token goes to this address only.
            trust_env=False, follow_redirects=False)

    def on_change(self, listener: Callable[[str], None]) -> None:
        self._listeners.append(listener)

    def set_identity(self, token: str | None) -> None:
        """Who the person is, for an engine that keeps people apart. Held in memory only."""
        self._identity = token or None

    def _headers(self) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._address.token}"}
        if self._identity:
            headers["X-Identity-Token"] = self._identity
        return headers

    def _set_state(self, state: str) -> None:
        if state == self.state:
            return
        if state == UNREACHABLE:
            self._gone_at = time.monotonic()
        self.state = state
        log.info("engine: %s", state)
        for listener in self._listeners:
            listener(state)

    def _answered(self, status: int) -> bool:
        """Record what an answer says about the engine; True when it accepted the request."""
        if status in (401, 403):
            self._set_state(REFUSED)
            return False
        self._set_state(REACHABLE)
        return 200 <= status < 300

    # ---------------------------------------------------------------- is it there

    async def check(self) -> bool:
        """Ask once whether the engine is there and accepts the token. Never raises."""
        try:
            res = await apart(self._http.get(CHECK_PATH, headers=self._headers()))
        except (httpx.HTTPError, RuntimeError):
            self._set_state(UNREACHABLE)
            return False
        if self._answered(res.status_code):
            self._read_keeps(res)
        return self.state == REACHABLE

    def _read_keeps(self, res: httpx.Response) -> None:
        try:
            self.keeps = res.json().get("keepsTurns") is True
        except (ValueError, AttributeError):
            self.keeps = False

    def _pause(self) -> float:
        """Until an engine that does not answer is asked for again: each second at first, since most drops are short."""
        return min(LOOK_EVERY_S, CHECK_AGAIN_S) if time.monotonic() - self._gone_at < 60 else CHECK_AGAIN_S

    async def back(self, until: float, *, fresh: bool) -> bool:
        """True as soon as the engine answers, False when it does not before `until`. Every second it is asked, whether or not the last
        question is still on its way: on a network that is gone a request can hang. `fresh`: nothing of the old connections is used."""
        if fresh:
            self._set_state(UNREACHABLE)
            old, self._http = self._http, self._client()
            self._aside(old.aclose())
        looks: set[asyncio.Task] = set()
        try:
            while (now := time.monotonic()) < until:
                looks.add(asyncio.create_task(self._look(), name="engine-look"))
                while (left := now + LOOK_EVERY_S - time.monotonic()) > 0:
                    if not looks:
                        await asyncio.sleep(left)
                        break
                    done, looks = await asyncio.wait(looks, timeout=left, return_when=asyncio.FIRST_COMPLETED)
                    if any(t.result() for t in done):
                        return True
            return False
        finally:
            for t in looks:
                await end_task(t)

    async def _look(self) -> bool:
        try:
            res = await apart(self._http.get(CHECK_PATH, headers=self._headers(), timeout=LOOK_S))
        except (httpx.HTTPError, RuntimeError):
            return False
        if res.status_code >= 500:              # what stands before the engine answers for it
            return False
        if self._answered(res.status_code):
            self._read_keeps(res)
        return True

    def stop_soon(self, turn_id: str) -> None:
        """Tell the engine that nobody wants the rest of this reply. It waits for nothing."""
        self._aside(self._http.post(STOP_PATH.format(id=quote(turn_id, safe="")), headers=self._headers()))

    def _aside(self, work) -> None:
        async def quietly() -> None:
            try:
                await apart(work)
            except (httpx.HTTPError, RuntimeError):
                pass
        task = asyncio.create_task(quietly(), name="engine-aside")
        self._leaving.add(task)
        task.add_done_callback(self._leaving.discard)

    async def watch(self) -> None:
        while True:
            await self.check()
            await asyncio.sleep(CHECK_EVERY_S if self.state == REACHABLE else self._pause())

    async def assistant_profile(self) -> dict | None:
        """The person's assistant settings, or None when they cannot be read now."""
        try:
            res = await apart(self._http.get(PROFILE_PATH, headers=self._headers()))
            found = res.json().get("assistant") if self._answered(res.status_code) else None
        except (httpx.HTTPError, RuntimeError, ValueError, AttributeError):
            return None
        return found if isinstance(found, dict) else None

    async def due_line(self, reminder_id: str) -> Line | None:
        """The line of a reminder or timer that has come due, decided by the engine's gate. The
        engine gives it once: ask when it can be said. None when there is nothing to say."""
        return await self._line(DUE_LINE_PATH, reminder_id)

    async def notice_line(self, notification_id: str) -> Line | None:
        """The same for a notification: the engine looks at the calendar once more first."""
        return await self._line(NOTICE_LINE_PATH, notification_id, LAST_LOOK_S)

    async def run_line(self, run_id: str, *, late: bool = False) -> Line | None:
        """The same for background work that this conversation began: its answer, given once, or with `late` that it takes longer."""
        return await self._line(RUN_LINE_PATH, run_id, params={"late": "true"} if late else None)

    async def run_state(self, run_id: str) -> str | None:
        """What background work is doing, in the engine's word for it. None when the engine does not say."""
        try:
            res = await apart(self._http.get(RUN_PATH.format(id=quote(run_id, safe="")), headers=self._headers()))
            return _text(_json(res.text), "state") if self._answered(res.status_code) else None
        except (httpx.HTTPError, RuntimeError):
            return None

    async def _line(self, path: str, item_id: str, timeout_s: float = CHECK_TIMEOUT_S, params: dict | None = None) -> Line | None:
        try:
            res = await apart(self._http.post(path.format(id=quote(item_id, safe="")), headers=self._headers(), params=params,
                                              timeout=httpx.Timeout(timeout_s, connect=CONNECT_TIMEOUT_S)))
            if not self._answered(res.status_code):
                return None
            answer = _json(res.text)
            said = [e.text for e in _whole_answer(answer) if isinstance(e, Sentence)]
        except (httpx.HTTPError, RuntimeError) as exc:
            log.warning("engine: a due line was not given: %s", type(exc).__name__)
            return None
        return Line(" ".join(said), _text(answer, "notificationId"), listen=answer.get("listen") is True) if said else None

    async def report(self, notification_id: str, state: str, reason: str | None = None) -> bool:
        """What became of a line, by voice. An engine that is away for a moment gets it when it is back:
        without it a line that was heard is shown once more."""
        until = time.monotonic() + REPORT_FOR_S
        while True:
            try:
                res = await apart(self._http.post(
                    RECEIPT_PATH.format(id=quote(notification_id, safe="")), headers=self._headers(),
                    json={"channel": "voice", "state": state} | ({"reason": reason} if reason else {})))
                self._answered(res.status_code)
                if res.status_code < 500:
                    return res.is_success
            except (httpx.HTTPError, RuntimeError):
                pass
            if time.monotonic() >= until:
                log.warning("engine: a receipt was not taken state=%s", state)
                return False
            await asyncio.sleep(REPORT_AGAIN_S)

    async def heard(self, turn_id: str, report: dict) -> bool:
        """What was heard of the reply to `turn_id`: a count and durations. True when the engine has it. Tried once:
        the next turn carries it otherwise. An engine of before this says that it does not know the address."""
        try:
            res = await apart(self._http.post(HEARD_PATH.format(id=quote(turn_id, safe="")), headers=self._headers(), json=report))
        except (httpx.HTTPError, RuntimeError):
            return False
        return self._answered(res.status_code) or res.status_code == 404

    async def take_back(self, turn_id: str) -> bool:
        """Whether the engine took back the turn that is being answered: it did nothing yet. Anything but a clear yes is a no, also from an
        engine that does not know the question: what was done once must not be done again."""
        try:
            res = await apart(self._http.post(TAKE_BACK_PATH.format(id=quote(turn_id, safe="")), headers=self._headers(),
                                              timeout=httpx.Timeout(TAKE_BACK_S, connect=CONNECT_TIMEOUT_S)))
            return self._answered(res.status_code) and _json(res.text).get("takenBack") is True
        except (httpx.HTTPError, RuntimeError):
            return False

    async def draft(self, text: str, session_id: str | None, utterance: str, revision: int) -> None:
        """Words that may still change, for the engine's reply model to start on. Nothing depends on it."""
        body = {"text": text, "utteranceId": utterance, "revision": revision} | ({"sessionId": session_id} if session_id else {})
        try:
            await apart(self._http.post(DRAFT_PATH, headers=self._headers(), json=body))
        except (httpx.HTTPError, RuntimeError):
            pass

    async def withdraw(self, utterance: str, revision: int) -> None:
        """The person went on speaking: the engine stops what it began on these words."""
        try:
            await apart(self._http.delete(f"{DRAFT_PATH}/{utterance}", headers=self._headers(), params={"revision": revision}))
        except (httpx.HTTPError, RuntimeError):
            pass

    async def events(self) -> AsyncIterator[tuple[str, dict]]:
        """The engine's events, for ever: a stream that ends is opened again where it stopped."""
        last = None
        while True:
            headers = self._headers() | {"Accept": "text/event-stream"}
            if last:
                headers["Last-Event-ID"] = last
            try:
                res = await apart(self._http.send(self._http.build_request(
                    "GET", EVENTS_PATH, headers=headers,
                    timeout=httpx.Timeout(CHECK_TIMEOUT_S, read=EVENTS_SILENCE_S)), stream=True))
                try:
                    if self._answered(res.status_code):
                        async for ref, kind, data in _frames(res, apart):
                            last = ref or last
                            try:
                                yield kind, _json(data)
                            except EngineUnavailable:
                                pass            # not an object: not an event this client uses
                finally:
                    await res.aclose()
            except (httpx.HTTPError, httpx.StreamError, RuntimeError):
                pass                            # said by check(), below and in watch()
            await asyncio.sleep(self._pause())

    async def reconnect(self) -> None:
        """Drop every open connection (the machine slept: they are dead but do not look it)."""
        old, self._http = self._http, self._client()
        await old.aclose()
        await self.check()

    async def close(self) -> None:
        for task in list(self._leaving):
            await end_task(task)
        await self._http.aclose()

    # ---------------------------------------------------------------- one turn

    async def turn(self, text: str, *, turn_id: str | None = None,
                   session_id: str | None = None, heard: dict | None = None,
                   draft: tuple[str, int] | None = None) -> AsyncIterator[Began | Shown | WorkBegun | Sentence | Done | Lost]:
        """The engine's reply to one heard turn. `heard` is a report that has no answer yet, `draft` the last draft of these
        words. Closing this closes the request, which is how the engine learns that the person interrupted."""
        body = {"text": text, "show": True}
        if turn_id:
            body["turnId"] = turn_id
        if session_id:
            body["sessionId"] = session_id
        if heard:
            body["heard"] = heard
        if draft:
            body["draft"] = {"utteranceId": draft[0], "revision": draft[1]}
        if self.keeps and turn_id is not None:
            events = across(self, body)
            try:
                async for event in events:
                    yield event
            finally:
                await events.aclose()
            return
        began, again, broke = False, turn_id is not None, False
        while True:
            events = self.attempt(body)
            try:
                async for event in events:
                    began = began or not isinstance(event, Began)
                    yield event
                return
            except EngineUnavailable as exc:
                exc.nothing_sent = exc.nothing_sent and not broke
                raise
            except httpx.HTTPError as exc:
                broke = True
                if again and not began:
                    again = False
                    log.info("engine: the connection broke before the reply, asking once more")
                    continue
                self._set_state(UNREACHABLE)
                raise EngineUnavailable(f"broken_{type(exc).__name__}") from None
            finally:
                await events.aclose()

    async def attempt(self, body: dict, seen: Seen | None = None) -> AsyncIterator[Began | Shown | WorkBegun | Sentence | Done]:
        """One request for the reply. `seen`: a turn that is asked for until it is there (lost.py). What was given of it before is passed over."""
        res = await self._open(body, seen)
        try:
            if not self._answered(res.status_code):
                raise EngineUnavailable(self.state if self.state == REFUSED
                                        else f"status_{res.status_code}", nothing_sent=self.state == REFUSED, lost=res.status_code in (502, 503, 504))
            if res.headers.get(SESSION_HEADER):
                yield Began(res.headers[SESSION_HEADER], res.headers.get(TURN_HEADER))
            kind = res.headers.get("content-type", "").partition(";")[0].strip().lower()
            if kind == "text/event-stream":
                async for event in self._stream(res, seen):
                    yield event
            else:
                await self._waited(res.aread(), seen)
                for event in _whole_answer(_json(res.text)):
                    yield event
        finally:
            await res.aclose()

    async def _open(self, body: dict, seen: Seen | None = None) -> httpx.Response:
        known_down = self.state == UNREACHABLE
        until = time.monotonic() + CONNECT_WAIT_S
        while True:
            req = self._http.build_request(
                "POST", TURN_PATH, json=body,
                headers=self._headers() | {"Accept": "text/event-stream"},
                timeout=httpx.Timeout(CHECK_TIMEOUT_S, connect=CONNECT_TIMEOUT_S, read=None))
            try:
                return await self._waited(self._http.send(req, stream=True), seen)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if seen is None and not known_down and time.monotonic() < until:
                    await asyncio.sleep(CONNECT_RETRY_S)
                    continue
                self._set_state(UNREACHABLE)
                raise EngineUnavailable(f"connect_{type(exc).__name__}", nothing_sent=True, lost=True) from None

    async def _waited(self, awaitable, seen: Seen | None = None):
        """The result, however slow, as long as the engine is there; at most REPLY_LIMIT_S, and with `seen` QUIET_S."""
        task = asyncio.ensure_future(awaitable)
        until = time.monotonic() + (REPLY_LIMIT_S if seen is None else QUIET_S)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=SLOW_CHECK_S)
                if done:
                    return task.result()
                if not await self.check():
                    raise EngineUnavailable(self.state, lost=self.state == UNREACHABLE)
                if time.monotonic() >= until:
                    raise EngineUnavailable("no_answer_in_time") if seen is None else EngineUnavailable("quiet", lost=True)
        finally:
            await end_task(task)

    async def _stream(self, res: httpx.Response, seen: Seen | None = None) -> AsyncIterator[Shown | WorkBegun | Sentence | Done]:
        last = -1
        async for _ref, kind, raw in _frames(res, lambda line: self._waited(line, seen)):
            if kind not in ("sentence", "done", "look", "run"):
                continue
            data = _json(raw)
            if kind == "run":
                if (run := _text(data, "runId")) is not None and (seen is None or run not in seen.runs):
                    if seen is not None:
                        seen.runs.add(run)
                    yield WorkBegun(run)
                continue
            if kind == "look":
                if seen is None or not seen.look:
                    if seen is not None:
                        seen.look = True
                    yield Shown(data)
                continue
            if kind == "sentence":
                index = data.get("index")
                if not isinstance(index, int) or index <= last:
                    raise EngineUnavailable("out_of_order")
                last = index
                if seen is not None:
                    if index <= seen.last:
                        continue                # said before the connection went
                    seen.last = index
                yield _sentence(data)
            else:
                yield _done(data)
                return
        raise EngineUnavailable("ended_early", lost=True)


async def _frames(res: httpx.Response, read) -> AsyncIterator[tuple[str, str, str]]:
    """(id, event, data) of each server-sent event; `read` awaits one line."""
    lines = res.aiter_lines()
    ref, kind, data = "", "message", []
    while True:
        line = await read(anext(lines, None))
        if line is None:
            return
        if not line:
            if data:
                yield ref, kind, "\n".join(data)
            ref, kind, data = "", "message", []
        elif line.startswith("event:"):
            kind = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif line.startswith("id:"):
            ref = line[3:].strip()


def _json(text: str) -> dict:
    try:
        found = json.loads(text)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise EngineUnavailable("not_understood")
    return found


def _sentence(data: dict) -> Sentence:
    """A sentence the engine decided. Anything else is not speech: it is refused, not guessed."""
    text, decision = data.get("text"), data.get("decision")
    if not isinstance(text, str) or decision not in SPOKEN_DECISIONS:
        raise EngineUnavailable("undecided_sentence")
    return Sentence(text, decision)


def _done(data: dict) -> Done:
    route, told = data.get("route"), data.get("told")
    return Done(_text(data, "sessionId"), data.get("endSession") is True, route if isinstance(route, str) else "",
                tuple(t for t in told if isinstance(t, str)) if isinstance(told, list) else (), _text(data, "runId"))


def _text(data: dict, name: str) -> str | None:
    found = data.get(name)
    return found if isinstance(found, str) and found else None


def _whole_answer(data: dict) -> list[Sentence | Done]:
    sentences = data.get("sentences")
    if not isinstance(sentences, list) or not all(isinstance(s, dict) for s in sentences):
        raise EngineUnavailable("not_understood")
    return [*map(_sentence, sentences), _done(data)]
