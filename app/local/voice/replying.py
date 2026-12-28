"""Whether this engine is making a reply for a person right now. A background run starts no model call
meanwhile (VOX-AGT-004 item 5), so a reply never waits behind one.

The reply model's stream (app/local/llm_adapter.py) says when it runs; the device's speaker says when
it plays, which is when the clauses still to come are being synthesized.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import aclosing, contextmanager
from functools import wraps

_streams = 0


@contextmanager
def replying() -> Iterator[None]:
    global _streams
    _streams += 1
    try:
        yield
    finally:
        _streams -= 1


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
        with replying():
            async with aclosing(stream(*args, **kwargs)) as words:
                async for word in words:
                    yield word
    return counted
