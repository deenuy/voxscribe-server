"""Talker over Caramel-2 (voxscribe.tts.caramel, MLX on Apple Silicon), with Kokoro behind it.

One engine and one worker thread per talker. The engine is loaded by warm() and never in a turn;
every call into it, and the rate conversion and levelling of each chunk (speech_dsp), runs on the
worker, so the event loop only moves finished chunks. Audio leaves at the playback rate (24 kHz).

A clause is spoken by the fallback (Kokoro) when this voice is not ready, when the worker is still
busy with an earlier clause, or when the clause fails before any of its audio was handed over: the
assistant is never silent because this voice is. A clause that fails after audio was handed over
(it ran past its length limit, a chunk was late, the engine raised) raises ClauseCutOff, so the
speaker never reports it played and it is recorded as not heard.

Only the engine's streaming call is used: its file-writing generation path is never called.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np
from voxscribe.tts.spoken_form import spoken_form

from app.local import tts_engine
from app.local.voice.speech_dsp import ClauseLeveller, Decimator
from app.local.voice.voice_provider import CARAMEL, KOKORO, VoiceStatus

log = logging.getLogger("app.local.tts")

CHUNK_TIMEOUT_S = 4.0       # longest wait for the next chunk (or the first)
CLAUSE_MIN_S = 8.0          # a clause may take max(this, twice its length limit) in all
BUSY_WAIT_S = 1.0           # how long a clause waits for the worker to finish an earlier one
LIMIT_BASE_S = 3.0          # length limit of a clause: base plus this much per word
LIMIT_PER_WORD_S = 0.8
# Warm-up clauses, one short and one long, synthesized at load and discarded.
WARM_UP = ("Okay.", "Thanks for waiting, I looked into it and here is what I found for you.")

_AUDIO, _END, _FAILED = "audio", "end", "failed"


class ClauseCutOff(RuntimeError):
    """A clause's audio stopped part way. Raised from its stream, so it is not heard."""


class _Unusable(Exception):
    """The weights cannot be used; the message is the reason health gives."""


def clause_limit_s(spoken: str) -> float:
    """The longest a clause's audio may run. A figure is read as several words, so each digit
    counts as one."""
    words = len(spoken.split()) + sum(ch.isdigit() for ch in spoken)
    return LIMIT_BASE_S + LIMIT_PER_WORD_S * words


def _load_caramel(weights_dir: Path, memory_limit_gb: float):
    import mlx.core as mx
    from voxscribe.tts.caramel import CaramelEngine
    from voxscribe.tts.caramel.engine import SAMPLE_RATE

    engine = CaramelEngine(weights_dir)
    # The constructor sets a 6 GB limit of its own, so the configured one is set after it.
    mx.set_memory_limit(int(memory_limit_gb * 1024**3))
    return engine, SAMPLE_RATE


def _check_weights(folder: Path) -> list[str]:
    from voxscribe.tts.caramel.weights import check

    return check(folder)


class CaramelTalker:
    sample_rate = tts_engine.PLAYBACK_RATE_HZ
    speed_fixed: bool = True    # Caramel-2's streaming call has one pace

    def __init__(self, *, weights_dir: Path, fallback, voice: str, memory_limit_gb: float,
                 get_voice_speed: Callable[[], tuple[str, float]] | None = None,
                 pronounce: Callable[[str], str] | None = None,
                 on_status: Callable[[str, str, str], None] | None = None,
                 load_engine: Callable[[Path, float], tuple[object, int]] | None = None,
                 check_weights: Callable[[Path], list[str]] | None = None,
                 chunk_timeout_s: float = CHUNK_TIMEOUT_S, clause_min_s: float = CLAUSE_MIN_S,
                 busy_wait_s: float = BUSY_WAIT_S) -> None:
        self._weights_dir = Path(weights_dir)
        self._fallback = fallback
        self._voice = voice
        self._memory_limit_gb = memory_limit_gb
        self._get_voice_speed = get_voice_speed or (lambda: ("", 1.0))
        self._pronounce = pronounce or spoken_form
        self._on_status = on_status
        # Test seams; None is the real engine and the manifest check.
        self._load_engine = load_engine or _load_caramel
        self._check_weights = check_weights or _check_weights
        self._chunk_timeout_s = chunk_timeout_s
        self._clause_min_s = clause_min_s
        self._busy_wait_s = busy_wait_s
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="caramel")
        self._loading: asyncio.Future | None = None
        self._ready = False
        self._engine = None
        self._native_rate = 0
        self._voices: frozenset[str] = frozenset()
        self._job: Future | None = None
        self._status = VoiceStatus(CARAMEL, KOKORO, tts_engine.KOKORO_VOICE,
                                   "the Caramel voice is still loading")

    @property
    def status(self) -> VoiceStatus:
        return self._status

    def _set_status(self, active: str, voice: str, reason: str) -> None:
        self._status = VoiceStatus(CARAMEL, active, voice, reason)
        if self._on_status is not None:
            self._on_status(active, voice, reason)

    # ---------------------------------------------------------------- loading

    async def warm(self) -> None:
        """Load and warm the engine once, on the worker. Never raises: a voice that cannot load
        leaves the fallback speaking, with the reason in the status."""
        if self._loading is None:
            self._loading = asyncio.ensure_future(self._load())
        try:
            await self._fallback.warm()
        except Exception as exc:  # noqa: BLE001 - the fallback still speaks without its cache
            log.warning("tts: the fallback voice did not warm: %s", type(exc).__name__)
        await asyncio.shield(self._loading)

    async def _load(self) -> None:
        try:
            await asyncio.get_running_loop().run_in_executor(self._worker, self._load_on_worker)
        except _Unusable as exc:
            reason = str(exc)
        except Exception as exc:  # noqa: BLE001 - any failure to load leaves Kokoro speaking
            reason = f"the Caramel voice failed to load: {type(exc).__name__}: {exc}"
        else:
            self._ready = True
            log.info("tts: the Caramel voice is ready voice=%s", self._voice)
            self._set_status(CARAMEL, self._voice, "")
            return
        log.warning("tts: Kokoro speaks instead of Caramel: %s", reason)
        self._set_status(KOKORO, tts_engine.KOKORO_VOICE, reason)

    def _load_on_worker(self) -> None:
        problems = self._check_weights(self._weights_dir)
        if problems:
            raise _Unusable(f"the Caramel weights in {self._weights_dir} do not match their "
                            f"manifest: {'; '.join(problems)}")
        engine, rate = self._load_engine(self._weights_dir, self._memory_limit_gb)
        Decimator(rate, self.sample_rate)           # a rate that cannot be converted fails here
        for text in WARM_UP:
            chunks = engine.stream(text, self._voice)
            try:
                for _ in chunks:
                    pass
            finally:
                getattr(chunks, "close", lambda: None)()
        self._engine, self._native_rate, self._voices = engine, rate, frozenset(engine.voices)

    # ---------------------------------------------------------------- speaking

    async def stream(self, text: str):
        # if not ready, or the worker is still busy after BUSY_WAIT_S: the fallback speaks it
        # submit one job: the worker streams the engine and hands each chunk to `queue`
        # loop: wait for the next item, at most the chunk timeout and what is left of the
        #   clause's time; audio is yielded, the end returns, a failure (or a timeout) sets the
        #   stop flag and is spoken by the fallback when nothing was yielded yet, else raises
        #   ClauseCutOff
        # finally: the stop flag, so a close or a cancel stops the worker at its next chunk
        if not self._ready or not await self._worker_free():
            source = self._fallback.stream(text)
            try:
                async for chunk in source:
                    yield chunk
            finally:
                await _close(source)
            return
        spoken = self._pronounce(text)
        voice_id, _speed = self._get_voice_speed()   # speed is ignored: this voice has one pace
        voice = voice_id if voice_id in self._voices else self._voice
        limit_s = clause_limit_s(spoken)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()
        self._job = self._worker.submit(self._synthesize_on_worker, spoken, voice, limit_s,
                                        stop, loop, queue)
        deadline = loop.time() + max(self._clause_min_s, 2 * limit_s)
        yielded, source = False, None
        try:
            while True:
                left = deadline - loop.time()
                try:
                    kind, item = await asyncio.wait_for(
                        queue.get(), max(0.0, min(self._chunk_timeout_s, left)))
                except TimeoutError:
                    kind = _FAILED
                    item = "the clause ran past its time limit" if left <= self._chunk_timeout_s \
                        else f"no audio for {self._chunk_timeout_s:g} s"
                if kind == _AUDIO:
                    yielded = True
                    yield item
                    continue
                if kind == _END and yielded:
                    return
                stop.set()
                reason = item or "the engine made no audio"
                if yielded:
                    log.warning("tts: a Caramel clause was cut off: %s", reason)
                    raise ClauseCutOff(reason)
                log.warning("tts: Caramel made no audio for a clause, Kokoro speaks it: %s", reason)
                source = self._fallback.stream(text)
                async for chunk in source:
                    yield chunk
                return
        finally:
            stop.set()
            await _close(source)

    async def _worker_free(self) -> bool:
        loop = asyncio.get_running_loop()
        until = loop.time() + self._busy_wait_s
        while self._job is not None and not self._job.done() and loop.time() < until:
            await asyncio.sleep(0.01)
        free = self._job is None or self._job.done()
        if not free:
            log.warning("tts: the Caramel worker is still busy, Kokoro speaks this clause")
        return free

    def _synthesize_on_worker(self, spoken: str, voice: str, limit_s: float,
                              stop: threading.Event, loop, queue: asyncio.Queue) -> None:
        def emit(kind: str, item=None) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (kind, item))
            except RuntimeError:                    # the event loop has closed
                stop.set()

        decimator = Decimator(self._native_rate, self.sample_rate)
        leveller = ClauseLeveller(self.sample_rate)
        limit = int(limit_s * self.sample_rate)
        emitted, chunks = 0, None
        try:
            chunks = self._engine.stream(spoken, voice)
            for raw in chunks:
                if stop.is_set():
                    return
                pcm = leveller.process(decimator.process(raw))
                emitted += len(pcm)
                if emitted > limit:
                    emit(_FAILED, f"the clause ran past its length limit of {limit_s:.1f} s")
                    return
                if len(pcm):
                    emit(_AUDIO, pcm)
            if not stop.is_set():
                tail = leveller.process(decimator.flush())
                if len(tail):
                    emit(_AUDIO, tail)
                emit(_END)
        except Exception as exc:  # noqa: BLE001 - named by type only: its message may hold the words
            emit(_FAILED, f"the engine raised {type(exc).__name__}")
        finally:
            getattr(chunks, "close", lambda: None)()

    async def synthesize(self, text: str) -> np.ndarray:
        try:
            chunks = [chunk async for chunk in self.stream(text)]
        except Exception:  # noqa: BLE001 - a line outside a reply is spoken whole by the fallback
            return await self._fallback.synthesize(text)
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32, copy=False)

    # Thinking lines, farewells and fixed phrases stay with the fallback for now: rendering them
    # in this voice needs a phrase cache keyed by provider (CA07).
    async def line(self, text: str) -> np.ndarray:
        line = getattr(self._fallback, "line", None)
        return await (line(text) if line is not None else self._fallback.fixed(text))

    async def fixed(self, phrase: str) -> np.ndarray:
        return await self._fallback.fixed(phrase)

    def close(self) -> None:
        self._worker.shutdown(wait=False, cancel_futures=True)


async def _close(source) -> None:
    aclose = getattr(source, "aclose", None)
    if aclose is not None:
        await aclose()
