"""Whether a person is talking with this engine, so that heavy work can make way for them.

A summary asks a large model for half a minute. Both models share one graphics processor, and a call that
has begun cannot be paused, so a reply beside it takes twenty seconds. `quiet()` waits until nobody has said
anything for a while before such a call begins.

It also says whether this engine is making a reply for a person right now. A background run starts no model call
meanwhile (VOX-AGT-004 item 5), so a reply never waits behind one.

The reply model's stream (app/local/llm_adapter.py) says when it runs; the device's speaker says when
it plays, which is when the clauses still to come are being synthesized.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from functools import wraps

_streams = 0
_for_nobody: ContextVar[bool] = ContextVar("for_nobody", default=False)
_heard_at: float | None = None
_wrote_at: float | None = None

QUIET_S = 60.0                  # nobody has said anything for this long
AT_MOST_S = 3 * 3600.0          # then the work is done anyway. It was 15 minutes: the summary of one talk then began in the middle of the next, threw the
                                # voice's model out of memory, and a person waited nine seconds for an answer
_POLL_S = 1.0
_NOTICE_S = 0.1                 # what gives way at once has to notice sooner


def heard() -> None:
    """A person said something to the assistant, on the engine's own microphone or a client's."""
    global _heard_at
    _heard_at = time.monotonic()


def wrote() -> None:
    """A person sent a message to the assistant. Kept apart from heard(): the answer to it must not wait for itself."""
    global _wrote_at
    _wrote_at = time.monotonic()


def lately(for_s: float, typed: bool = True) -> bool:
    """Whether a reply is being made, or a person talked (or, with `typed`, wrote) within `for_s`."""
    return _streams > 0 or any(at is not None and time.monotonic() - at < for_s for at in (_heard_at, _wrote_at if typed else None))


def last() -> tuple[float | None, float | None]:
    """When a person talked and when they wrote last. Another value than before: they did since."""
    return _heard_at, _wrote_at


async def quiet(app, *, for_s: float = QUIET_S, at_most_s: float = AT_MOST_S, typed: bool = False) -> bool:
    """Return once nobody has talked to the assistant for `for_s` (True), or after `at_most_s` (False). `typed`, for the large model: nor
    written to it, and no spoken conversation is open, however long the person has been silent in it."""
    if no_model_to_share(app):
        return True
    until = time.monotonic() + at_most_s
    while reply_in_progress(app) or lately(for_s, typed) or typed and conversing(app):
        if time.monotonic() >= until:
            return False
        await asyncio.sleep(_POLL_S)
    return True


async def until_heard() -> None:
    """Return when a person says something from now on: what is running for nobody in particular then stops."""
    before = _heard_at
    while _heard_at == before:
        await asyncio.sleep(_NOTICE_S)


@contextmanager
def replying() -> Iterator[None]:
    global _streams
    _streams += 1
    try:
        yield
    finally:
        _streams -= 1


@contextmanager
def for_nobody() -> Iterator[None]:
    """A request that keeps the reply model ready, about once a minute. Nobody waits for it, so nothing gives way to it: counted as a reply, it made
    long work throw away the model call it was in and begin it again, every minute."""
    token = _for_nobody.set(True)
    try:
        yield
    finally:
        _for_nobody.reset(token)


def no_model_to_share(app) -> bool:
    return getattr(getattr(app.state, "settings", None), "providers", None) == "fake"


def conversing(app) -> bool:
    """Whether a spoken conversation is open, a client's or the device's. Each ends by itself when no turn comes."""
    clients, device = getattr(app.state, "client_sessions", None), getattr(app.state, "voice_host", None)
    return bool(getattr(clients, "_open", None)) or getattr(device, "_open", None) is not None


def reply_in_progress(app) -> bool:
    if _streams:
        return True
    ports = getattr(getattr(app.state, "voice_host", None), "ports", None)
    return bool(getattr(getattr(ports, "audio_out", None), "is_playing", False))


def while_replying(stream):
    """Decorates the function that streams a reply's words: the reply is in progress while they come,
    and until the caller closes the stream."""
    @wraps(stream)
    async def counted(*args, **kwargs):
        if _for_nobody.get():
            async with aclosing(stream(*args, **kwargs)) as words:
                async for word in words:
                    yield word
            return
        with replying():
            async with aclosing(stream(*args, **kwargs)) as words:
                async for word in words:
                    yield word
    return counted
