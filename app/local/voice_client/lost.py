"""One reply across a connection that goes and comes back (VOX-RPL-013, VOX-WAK-013).

    across(link, body)      the reply to one turn, as `EngineLink.turn` gives it, and `Lost` when the person should hear why nothing comes

The question is kept here, in memory, for as long as its reply is owed: a minute at most. Each second the engine is looked for. When it is
there again the same turn is asked for, with the same id: the engine went on without us or never had it, and either way runs it once
(app/local/turns/kept.py). What was given before is not given twice. Only for an engine that says that it keeps turns. With an older one a
second request could do things a second time.

An engine that is there and says nothing for QUIET_S is asked for the same turn on a new connection: the old one may be dead and not know it.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("app.local.voice_client.lost")

SAY_AFTER_S = 8.0               # without a word from the engine, and with the connection gone
KEPT_FOR_S = 60.0               # later an answer would come out of nowhere. The person is told, and asks again
QUIET_S = 12.0
LOOK_AGAIN_S = 0.5              # whether the connection went meanwhile


@dataclass(frozen=True)
class Lost:
    """The connection is gone and nothing came for a while: whoever speaks says so."""


@dataclass
class Seen:
    """What was given of this reply, so that it is not given again."""

    last: int = -1
    look: bool = False
    runs: set[str] = field(default_factory=set)
    heard_at: float = field(default_factory=time.monotonic)
    away: bool = False          # since the last word of the engine the connection went
    arrived: bool = False       # some of the request may have reached the engine

    def heard(self) -> None:
        self.heard_at, self.away = time.monotonic(), False


async def across(link, body: dict) -> AsyncIterator:
    from app.local.voice_client.link import end_task        # link.py uses this module

    words: asyncio.Queue = asyncio.Queue()
    seen, said, over = Seen(), False, False
    reading = asyncio.create_task(_read(link, body | {"keep": True}, seen, words), name="voice-reply-read")
    item: asyncio.Future | None = None
    try:
        while True:
            item = item or asyncio.ensure_future(words.get())
            left = SAY_AFTER_S - (time.monotonic() - seen.heard_at)
            await asyncio.wait({item, reading}, timeout=None if said else max(0.0, left) if seen.away else min(LOOK_AGAIN_S, max(0.05, left)), return_when=asyncio.FIRST_COMPLETED)
            if not item.done():
                if reading.done():
                    reading.result()                        # it ends with its last word in the queue: this is a fault of ours, and it is told
                    if words.empty():
                        raise RuntimeError("the reply ended without an end")
                elif not said and seen.away and time.monotonic() - seen.heard_at >= SAY_AFTER_S:
                    said = True
                    yield Lost()
                continue
            event, item = item.result(), None
            if event is None or isinstance(event, Exception):
                over = True
                if event is None:
                    return
                raise event
            yield event
    finally:
        if item is not None:
            item.cancel()
        await end_task(reading)
        if not over:                    # the person spoke over it, or ended the conversation. The engine does not take our leaving for that
            link.stop_soon(body["turnId"])


async def _read(link, body: dict, seen: Seen, words: asyncio.Queue) -> None:
    from app.local.voice_client.link import REPLY_LIMIT_S, Began, EngineUnavailable

    until = None
    while True:
        try:
            async for event in link.attempt(body, seen):
                if not isinstance(event, Began):        # the engine has the turn: that is no word of the reply
                    seen.heard()
                until = None
                words.put_nowait(event)
            words.put_nowait(None)
            return
        except EngineUnavailable as exc:
            if not exc.lost:
                words.put_nowait(exc)
                return
            quiet, reason = exc.reason == "quiet", exc.reason
            seen.arrived = seen.arrived or not exc.nothing_sent
        except httpx.HTTPError as exc:
            quiet, reason, seen.arrived = False, type(exc).__name__, True
        now = time.monotonic()
        if quiet and now - seen.heard_at >= REPLY_LIMIT_S:
            words.put_nowait(EngineUnavailable("no_answer_in_time"))
            return
        if until is None:
            until = now + KEPT_FOR_S
        seen.away = seen.away or not quiet
        log.info("engine: the reply is asked for again reason=%s", reason)
        if not await link.back(until, fresh=not quiet):
            words.put_nowait(EngineUnavailable("lost", nothing_sent=not seen.arrived))
            return
        if not link.keeps:              # an older engine came back in its place: it could do the same twice
            words.put_nowait(EngineUnavailable("older_engine", nothing_sent=not seen.arrived))
            return
