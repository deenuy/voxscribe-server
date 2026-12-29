"""Words dictated into a field of the app, on this machine from beginning to end.

The sound comes from the microphone this program has, the words from the recognizer that hears a conversation, and both stay
here: the words go to the app over the pipe it started this program with. Nothing of it is sent to the engine, written to a
file or logged: only how long it was and why it ended.

    {"event": "dictation", "data": {"id", "phase": "listening"}}    the microphone is open. Said when it is, never before
                                    {"id", "words"}                 all words so far; the last ones may still change
                                    {"id", "level"}                 how loud it is, 0 to 1
                                    {"id", "phase": "writing"}      it is no longer listened to; the last words are on their way
                                    {"id", "phase": "off", "reason", "text"}    `text` null: thrown away, or it broke

It ends when the person says so, after two seconds of silence behind their words, after ten in which nothing was said, after
sixty in any case, when the sound stops coming, and when a conversation begins. With the wake phrase off the microphone is
open for the dictation alone. With it on, what is said is no wake phrase (voice/held.py).
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import numpy as np

from app.local.voice.host import SAMPLE_RATE
from app.local.voice_client.levels import level

log = logging.getLogger("app.local.voice_client")

LIMIT_MS = 60_000
QUIET_MS = 2_000
NOTHING_MS = 10_000
PIECE = SAMPLE_RATE // 10           # a tenth of a second
NO_SOUND_S = 2.0
POLL_S = 0.1

STOPPED, SILENCE, NOTHING, TIME = "stopped", "silence", "nothing", "time"
CONVERSATION, REPLACED, CANCELLED, AWAY, FAILED = "conversation", "replaced", "cancelled", "no_microphone", "failed"


class Words:
    """What the recognizer made of the sound so far, and whether that is the end of it. `push` and `finish` take time: they
    are called in a thread, one after the other."""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._said: list[str] = []
        self._open = ""             # the piece that is still being said
        self._spoke_at = 0          # where speech was last heard

    @property
    def text(self) -> str:
        return " ".join(filter(None, (*self._said, self._open)))

    @property
    def ms(self) -> int:
        return self._stream.heard_ms

    def push(self, sound: np.ndarray) -> str | None:
        """Why the dictation is over, or None while it goes on."""
        self._take(self._stream.push(sound))
        for segment in self._stream.pop_partials():
            self._open = segment.text
        if self._stream.speaking:
            self._spoke_at = self.ms
        if self.ms >= LIMIT_MS:
            return TIME
        quiet = self.ms - self._spoke_at
        if self.text and quiet >= QUIET_MS:
            return SILENCE
        return NOTHING if not self.text and quiet >= NOTHING_MS else None

    def finish(self) -> str:
        self._take(self._stream.flush())
        return self.text

    def _take(self, segments) -> None:
        if segments:
            self._said += [s.text for s in segments]
            self._open = ""


class Dictation:
    """One at a time. `tell(data)` sends a message to the app."""

    def __init__(self, host, tell: Callable[[dict], None]) -> None:
        self._host = host
        self._tell = tell
        self._task: asyncio.Task | None = None
        self._stop, self._begun = asyncio.Event(), asyncio.Event()
        self._why = CANCELLED

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, ref: str) -> None:
        """Open the microphone and listen. Raises DeviceUnavailable. The caller has seen to it that no conversation is open."""
        await self.end(REPLACED)
        host = self._host
        words = Words(host.ports.recognizer.open_stream("dictation"))
        host.held.hold(LIMIT_MS / 1000 + 5)
        try:
            await host.ports.audio_in.start()       # does nothing when it is open for the wake phrase
        except BaseException:
            await self._close()
            raise
        self._stop.clear()
        self._begun.clear()
        self._why = CANCELLED
        self._task = asyncio.create_task(self._run(ref, words), name="dictation")
        await self._begun.wait()            # a task that is cancelled before its first step never closes anything

    def stop(self) -> None:
        """The person is done: the words so far are finished."""
        self._stop.set()

    async def end(self, why: str) -> None:
        """Thrown away. The microphone is closed when this returns."""
        if self.active:
            self._why = why
            self._task.cancel()             # once: a second one would interrupt the closing
            await asyncio.wait({self._task})

    async def _close(self) -> None:
        self._host.held.hold(0)
        await self._host.rest_microphone()

    async def _run(self, ref: str, words: Words) -> None:
        self._begun.set()
        reason, text = FAILED, None
        audio = self._host.ports.audio_in
        sound = audio.subscribe()
        try:
            try:
                self._tell({"id": ref, "phase": "listening"})
                reason = await self._listen(ref, words, sound)
            finally:
                audio.unsubscribe(sound)
                await self._close()
            self._tell({"id": ref, "phase": "writing"})
            text = await asyncio.to_thread(words.finish)
        except asyncio.CancelledError:
            reason, text = self._why, None
        except Exception as exc:  # noqa: BLE001 - its text could hold words
            log.error("dictation: failed error=%s", type(exc).__name__)
            reason, text = FAILED, None
        finally:
            self._tell({"id": ref, "phase": "off", "reason": reason, "text": text})
            log.info("dictation: over ms=%d reason=%s", words.ms, reason)

    async def _listen(self, ref: str, words: Words, sound: asyncio.Queue) -> str:
        """Hear until something ends it, and say why. Sound that comes while words are recognised waits in `heard`."""
        loop, audio = asyncio.get_running_loop(), self._host.ports.audio_in
        heard: list[np.ndarray] = []
        came, more = loop.time(), asyncio.Event()

        async def pump() -> None:
            nonlocal came
            while True:
                chunk = await sound.get()
                came = loop.time()
                if not audio.capture_muted():       # a cue of our own is not dictated
                    heard.append(np.asarray(chunk, dtype=np.float32).reshape(-1))
                    more.set()

        pumping = asyncio.create_task(pump(), name="dictation-sound")
        rest, sent = np.zeros(0, dtype=np.float32), ""
        try:
            while True:
                if self._host.in_conversation:
                    return CONVERSATION
                stopping = self._stop.is_set()      # looked at first, so what was said before the press is still taken
                fresh = [rest, *heard]
                heard.clear()
                more.clear()
                rest = np.concatenate(fresh)
                while len(rest) >= PIECE or stopping and len(rest):
                    piece, rest = rest[:PIECE], rest[PIECE:]
                    self._tell({"id": ref, "level": level(piece)})
                    over = await asyncio.to_thread(words.push, piece)
                    if words.text != sent:
                        sent = words.text
                        self._tell({"id": ref, "words": sent})
                    if over is not None:
                        return over
                if stopping:
                    return STOPPED
                if loop.time() - came > NO_SOUND_S:
                    return AWAY                     # unplugged, or turned off with the wake phrase
                try:
                    await asyncio.wait_for(more.wait(), POLL_S)
                except TimeoutError:
                    pass
        finally:
            pumping.cancel()
