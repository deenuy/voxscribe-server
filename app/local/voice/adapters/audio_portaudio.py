"""AudioIn and AudioOut over the process AudioEngine (sounddevice / PortAudio).

The AudioEngine's lifetime belongs to the app (app.py starts and stops it, the capture watchdog
reopens it), so with an engine that runs `start()` and `stop()` do nothing. An engine whose device
was missing when the app started is started here: the host calls `start()` again until a microphone
appears, and DeviceUnavailable says which device is missing. With `owned=True` (the voice client)
the microphone is open only between `start()` and `stop()`. Without an engine, `PortAudioIn` opens
its own capture stream between `start()` and `stop()` (the old wake loop's fallback) and
`PortAudioOut` is unavailable: replies are not synthesised, cues still play.
`monotonic_ms` is the engine's clock, shared with the echo guard; the host's Clock uses it.

Barge-in (T13): `PortAudioIn.echo_cancelled` tells the host whether capture is cleaned against
playback, which is what lets it read capture energy during a reply as the user's voice, and
`PortAudioOut.play_clause(..., on_played=)` reports when a clause has been played to its end.
A clause arrives in chunks (the streamed speech ports, CA03) and is one playback throughout.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import struct
import subprocess
import wave

import numpy as np

from app.local.audio_engine import AudioDeviceError, monotonic_ms
from app.local.voice.host import NO_MICROPHONE, NO_SPEAKER, DeviceUnavailable

__all__ = ["PortAudioIn", "PortAudioOut", "monotonic_ms"]

log = logging.getLogger("app.local.voice.audio")

CAPTURE_RATE = 16_000
CHUNK_FRAMES = 512            # 32 ms at the capture rate, the AudioEngine block size
DIRECT_QUEUE_CHUNKS = 512
CUE_TIMEOUT_S = 3
CUE_PLAYER = "afplay"
# A cue is muted from capture for as long as it can be heard (cue_audible_ms) and CHIME_DECAY_MS
# after that, which covers the player's start-up and the room's reverb. CHIME_DURATION_MS stands
# in when the file cannot be read. Two earlier rules were both wrong: a fixed 800 ms let the end
# of the acknowledgement cue reach the recognizer (PL59), and the file's whole length (about
# 1.65 s for the system cues, most of it silent padding) muted the person for two seconds right
# after the wake phrase and after every turn, so words said then were lost.
CHIME_DURATION_MS = 1700
CHIME_DECAY_MS = 300          # player start-up and room reverb, still muted from capture
CUE_SILENT_BELOW = 0.01       # of the cue's peak: below this the cue has ended


@functools.lru_cache(maxsize=16)
def cue_duration_ms(path: str) -> int:
    """How long the cue at `path` plays, from its header (AIFF or WAV); CHIME_DURATION_MS when
    it cannot be read."""
    try:
        if path.lower().endswith((".wav", ".wave")):
            with wave.open(path, "rb") as w:
                return round(w.getnframes() * 1000 / w.getframerate())
        with open(path, "rb") as f:
            head = f.read(12)
            if head[:4] != b"FORM" or head[8:12] not in (b"AIFF", b"AIFC"):
                return CHIME_DURATION_MS
            while True:
                chunk = f.read(8)
                if len(chunk) < 8:
                    return CHIME_DURATION_MS
                kind, size = chunk[:4], struct.unpack(">I", chunk[4:])[0]
                if kind == b"COMM":
                    comm = f.read(18)
                    frames = struct.unpack(">I", comm[2:6])[0]
                    rate = _extended(comm[8:18])
                    return round(frames * 1000 / rate) if rate > 0 else CHIME_DURATION_MS
                f.seek(size + (size & 1), 1)
    except (OSError, EOFError, struct.error, wave.Error, ValueError, ZeroDivisionError):
        return CHIME_DURATION_MS


@functools.lru_cache(maxsize=16)
def cue_audible_ms(path: str) -> int:
    """How long the cue at `path` can be heard: up to its last sample above CUE_SILENT_BELOW of
    its peak. Its whole length (cue_duration_ms) when the samples cannot be read."""
    whole = cue_duration_ms(path)
    try:
        samples, rate = _cue_samples(path)
    except (OSError, EOFError, struct.error, wave.Error, ValueError, ZeroDivisionError):
        return whole
    if samples is None or not len(samples) or rate <= 0:
        return whole
    level = np.abs(samples)
    peak = float(level.max())
    if peak <= 0:
        return whole
    last = int(np.nonzero(level > CUE_SILENT_BELOW * peak)[0][-1])
    return min(whole, round((last + 1) * 1000 / rate))


def _cue_samples(path: str):
    """(the loudest channel's samples as floats, the sample rate) of a WAV or AIFF cue, or
    (None, 0) for a format not read here (compressed, or an unusual sample width)."""
    if path.lower().endswith((".wav", ".wave")):
        with wave.open(path, "rb") as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            return _pcm(w.readframes(w.getnframes()), channels, width, big_endian=False), rate
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] != b"FORM" or head[8:12] not in (b"AIFF", b"AIFC"):
            return None, 0
        channels = width = 0
        rate = 0.0
        big_endian = True
        while True:
            chunk = f.read(8)
            if len(chunk) < 8:
                return None, 0
            kind, size = chunk[:4], struct.unpack(">I", chunk[4:])[0]
            if kind == b"COMM":
                comm = f.read(size + (size & 1))
                channels = struct.unpack(">H", comm[0:2])[0]
                width = (struct.unpack(">H", comm[6:8])[0] + 7) // 8
                rate = _extended(comm[8:18])
                coding = comm[18:22] if head[8:12] == b"AIFC" else b"NONE"
                if coding not in (b"NONE", b"sowt"):
                    return None, 0
                big_endian = coding != b"sowt"
            elif kind == b"SSND":
                if not channels:
                    return None, 0
                offset = struct.unpack(">I", f.read(4))[0]
                f.seek(4 + offset, 1)
                return _pcm(f.read(size - 8 - offset), channels, width, big_endian), rate
            else:
                f.seek(size + (size & 1), 1)


def _pcm(data: bytes, channels: int, width: int, big_endian: bool):
    """Interleaved integer samples as the loudest channel's floats; None for an unread width."""
    if channels < 1 or width not in (1, 2, 3, 4):
        return None
    frames = len(data) // (channels * width)
    raw = np.frombuffer(data[:frames * channels * width], dtype=np.uint8).reshape(-1, width)
    if not big_endian:
        raw = raw[:, ::-1]
    value = np.zeros(len(raw), dtype=np.int64)
    for i in range(width):
        value = (value << 8) | raw[:, i]
    value = np.where(value >= 1 << (8 * width - 1), value - (1 << 8 * width), value)
    return np.abs(value.reshape(-1, channels)).max(axis=1).astype(np.float64)


def _extended(b: bytes) -> float:
    """An AIFF sample rate: an 80-bit IEEE 754 extended float, big-endian."""
    exponent = ((b[0] & 0x7F) << 8 | b[1]) - 16383
    mantissa = int.from_bytes(b[2:10], "big")
    value = mantissa * 2.0 ** (exponent - 63)
    return -value if b[0] & 0x80 else value


class PortAudioIn:
    sample_rate = CAPTURE_RATE

    def __init__(self, engine=None, *, owned: bool = False) -> None:
        self._engine = engine
        self._owned = owned
        self._direct_qs: list[asyncio.Queue] = []
        self._stream = None

    @property
    def engine(self):
        """The AudioEngine behind this port, or None."""
        return self._engine

    async def start(self) -> None:
        if self._engine is not None:
            try:
                await self._engine.start()          # does nothing when it runs already
            except AudioDeviceError as exc:
                raise DeviceUnavailable(NO_MICROPHONE if exc.kind == "input"
                                        else NO_SPEAKER) from exc
        elif self._stream is None:
            import sounddevice as sd

            loop = asyncio.get_running_loop()

            def _cb(indata, frames, t, status):
                chunk = indata[:, 0].copy()
                for q in list(self._direct_qs):
                    loop.call_soon_threadsafe(_offer, q, chunk)

            try:
                stream = sd.InputStream(samplerate=CAPTURE_RATE, channels=1, dtype="float32",
                                        blocksize=CHUNK_FRAMES, callback=_cb)
                stream.start()
            except sd.PortAudioError as exc:
                raise DeviceUnavailable(NO_MICROPHONE) from exc
            self._stream = stream
            log.info("voice audio: mic open (direct stream)")

    async def stop(self) -> None:
        if self._engine is not None and self._owned:
            await self._engine.stop()
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def subscribe(self) -> asyncio.Queue:
        if self._engine is not None:
            return self._engine.subscribe()
        q: asyncio.Queue = asyncio.Queue(maxsize=DIRECT_QUEUE_CHUNKS)
        self._direct_qs.append(q)
        return q

    def unsubscribe(self, queue) -> None:
        if self._engine is not None:
            self._engine.unsubscribe(queue)
        elif queue in self._direct_qs:
            self._direct_qs.remove(queue)

    @property
    def echo_cancelled(self) -> bool:
        """True when the engine's canceller removes the assistant's voice from capture."""
        aec = getattr(self._engine, "aec", None) if self._engine is not None else None
        return bool(aec is not None and aec.echo_cancellation)

    def capture_muted(self) -> bool:
        # EchoGuard: time-based mute for the playback plus its tail. No engine, no playback.
        if self._engine is None:
            return False
        return self._engine.echo_guard.observe(None, None)[0] == "muted"


class PortAudioOut:
    def __init__(self, engine=None, *, holds: bool = False) -> None:
        self._engine = engine
        self.available = engine is not None
        self.hold = self._hold if holds else None       # None: a reply that is interrupted ends (voice/barge_in.py only_listening)

    async def play(self, pcm_float32_mono, sample_rate: int, *, on_played=None) -> None:
        """Queue audio; returns once queued. on_played runs when all of it has been played."""
        if self._engine is None:
            return
        if sample_rate != self._engine.playback_rate:
            raise ValueError(f"playback runs at {self._engine.playback_rate} Hz, got {sample_rate}")
        await self._engine.play(pcm_float32_mono, block=True, on_played=on_played)

    async def play_clause(self, clause, *, on_played=None) -> None:
        """Queue one clause chunk by chunk as its audio arrives; returns once the last is queued.

        Each chunk is queued the moment it exists. From the first chunk to the end of the
        clause's audio the engine counts as playing, so a late chunk is a silence inside the
        clause and not a second playback. on_played rides behind the last chunk and runs when
        the engine has written it. Once playback is cancelled no further chunk of this clause
        is queued and on_played never runs: the clause was not heard.
        """
        engine = self._engine
        if engine is None:
            return
        if clause.sample_rate != engine.playback_rate:
            raise ValueError(f"playback runs at {engine.playback_rate} Hz, "
                             f"got {clause.sample_rate}")
        generation = engine.cancel_generation
        started = False
        try:
            async for chunk in clause.audio:
                if engine.cancel_generation != generation:
                    return                      # cut short: the rest is never played
                if not getattr(chunk, "size", len(chunk)):
                    continue
                await engine.play(chunk, block=True)
                if not started:
                    started = True
                    engine.clause_started()
            if started and on_played is not None and engine.cancel_generation == generation:
                # An empty chunk carries the callback: the engine reaches it only after every
                # sample before it has been written, and drops it if playback is cancelled.
                await engine.play(_END_OF_CLAUSE, block=True, on_played=on_played)
        finally:
            if started:
                engine.clause_ended()

    async def play_file(self, path: str) -> None:
        # The cue plays through afplay, outside the engine's playback queue, so the echo guard
        # is pre-armed for it here, before the device hears it: capture is muted for as long as
        # the cue can be heard and its room decay, and the cue never reaches the recognizer or
        # the wake gate.
        if self._engine is not None:
            self._engine.echo_guard.notify_chime(cue_audible_ms(path) + CHIME_DECAY_MS)
        try:
            await asyncio.to_thread(subprocess.run, [CUE_PLAYER, path], check=False,
                                    timeout=CUE_TIMEOUT_S)
        except Exception:
            pass

    def stop_playback(self) -> None:
        if self._engine is not None:
            self._engine.cancel_playback()

    def _hold(self, on: bool) -> None:
        """Silence at once, and with False on from the same place. Playback that is stopped meanwhile is over."""
        if self._engine is not None:
            self._engine.held = on

    @property
    def is_playing(self) -> bool:
        return self._engine is not None and self._engine.is_playing

    def playback_ref(self) -> np.ndarray:
        if self._engine is None:
            return np.zeros(0, dtype=np.float32)
        return np.asarray(self._engine.playback_ref(), dtype=np.float32)


_END_OF_CLAUSE = np.zeros(0, dtype=np.float32)


def _offer(q: asyncio.Queue, chunk) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    q.put_nowait(chunk)
