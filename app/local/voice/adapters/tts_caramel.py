"""Talker over Caramel-2 (voxscribe.tts.caramel, MLX on Apple Silicon).

One engine and one worker thread per talker. The engine is loaded by warm() and never in a turn;
every call into it, and the rate conversion and levelling of each chunk (speech_dsp), runs on the
worker, so the event loop only moves finished chunks. Audio leaves at the playback rate (24 kHz).

Failure policy: once a CaramelTalker is built, Kokoro may speak only if Caramel's model load
fails outright (checked via _load_failed). After that one failure everything is delegated to
the fallback for the life of the talker.

In every other case there is no Kokoro audio:

  - While still loading: a reply clause waits for readiness up to LOAD_WAIT_S then is dropped;
    line() and fixed() return empty audio immediately.
  - Worker busy when a line or phrase is asked: returns empty audio immediately (not queued).
  - Reply clause that Caramel fails on, stalls, or runs past its limit before any audio: retried
    once on Caramel; if the retry also fails, the clause is dropped (not spoken), logged at
    WARNING. For line() and fixed(): return empty audio, log WARNING, do not cache.
  - A reply clause that fails after some audio was already handed over: ClauseCutOff is raised.

Only the engine's streaming call is used: its file-writing generation path is never called.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np
from voxscribe.tts.spoken_form import spoken_form

from app.local import tts_engine
from app.local.voice import caramel_voices
from app.local.voice.adapters import mlx_memory
from app.local.voice.speech_dsp import ClauseLeveller, Decimator
from app.local.voice.voice_provider import CARAMEL, KOKORO, VoiceStatus

log = logging.getLogger("app.local.tts")

CHUNK_TIMEOUT_S = 4.0       # longest wait for the next chunk (or the first)
CLAUSE_MIN_S = 8.0          # a clause may take max(this, twice its length limit) in all
BUSY_WAIT_S = 1.0           # how long line()/fixed() wait for the worker before returning empty
LOAD_WAIT_S = 20.0          # how long a reply clause waits for the engine to finish loading
LIMIT_BASE_S = 3.0          # length limit of a clause: base plus this much per word
LIMIT_PER_WORD_S = 0.8
# Warm-up clauses, one short and one long, synthesized at load and discarded.
TOUCH_TEXT = "Okay."        # what touch() renders and discards to keep the model in memory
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


def _install_voices(engine, folder: Path) -> list[str]:
    return caramel_voices.install(engine, folder)


class CaramelTalker:
    sample_rate = tts_engine.PLAYBACK_RATE_HZ
    speed_fixed: bool = True    # Caramel-2's streaming call has one pace

    def __init__(self, *, weights_dir: Path, fallback, voice: str, memory_limit_gb: float,
                 get_voice_speed: Callable[[], tuple[str, float]] | None = None,
                 pronounce: Callable[[str], str] | None = None,
                 on_status: Callable[[str, str, str], None] | None = None,
                 load_engine: Callable[[Path, float], tuple[object, int]] | None = None,
                 check_weights: Callable[[Path], list[str]] | None = None,
                 voices_dir: Path | str | None = None,
                 install_voices: Callable[[object, Path], list[str]] | None = None,
                 chunk_timeout_s: float = CHUNK_TIMEOUT_S, clause_min_s: float = CLAUSE_MIN_S,
                 busy_wait_s: float = BUSY_WAIT_S, wired_gb: float = 0.0) -> None:
        self._weights_dir = Path(weights_dir)
        self._fallback = fallback
        self._voice = voice
        self._memory_limit_gb = memory_limit_gb
        self._wired_gb = wired_gb       # of the model kept in memory for good (mlx_memory.py); 0 leaves it to the system
        self._get_voice_speed = get_voice_speed or (lambda: ("", 1.0))
        self._pronounce = pronounce or spoken_form
        self._on_status = on_status
        # Test seams; None is the real engine and the manifest check.
        self._load_engine = load_engine or _load_caramel
        self._check_weights = check_weights or _check_weights
        # Added voice profiles (caramel_voices.py); None means the release's voices only.
        self._voices_dir = Path(voices_dir).expanduser() if voices_dir else None
        self._install_voices = install_voices or _install_voices
        self._gains: dict[str, float] = {}      # added voice -> linear gain on its audio
        self._voice_note = ""       # why the voice asked for is not the one speaking, if so
        self._chunk_timeout_s = chunk_timeout_s
        self._clause_min_s = clause_min_s
        self._busy_wait_s = busy_wait_s
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="caramel")
        self._loading: asyncio.Future | None = None
        self._ready = False
        self._load_failed = False
        self._engine = None
        self._native_rate = 0
        self._voices: frozenset[str] = frozenset()
        # In-memory caches for fixed lines (thinking lines, farewells) and fixed phrases (cues,
        # refusals). Each is keyed by (voice_id, spoken_text) and owned by this talker instance.
        # A new provider, voice or weights revision means a new talker instance (or a different
        # key), so an old clip from a previous revision is never served.
        # The host's warm-lines task fills these caches before the first turn, so a cache hit
        # during a turn costs nothing. A miss synthesizes via _synth_line_via_stream, which
        # applies the same per-chunk and per-clause time limits as stream() does.
        self._line_cache: dict[tuple[str, str], np.ndarray] = {}
        self._fixed_cache: dict[tuple[str, str], np.ndarray] = {}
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
            self._set_status(CARAMEL, self._voice, self._voice_note)
            # Absorb the cold-start penalty here so the first reply clause is not the model's
            # first ever generation. The result fills the cache; failures are silently ignored.
            await self._prerender_first_thinking_line()
            return
        self._load_failed = True
        log.warning("tts: Caramel failed to load, Kokoro speaks for the life of this talker: %s",
                    reason)
        self._set_status(KOKORO, tts_engine.KOKORO_VOICE, reason)

    def _load_on_worker(self) -> None:
        problems = self._check_weights(self._weights_dir)
        if problems:
            raise _Unusable(f"the Caramel weights in {self._weights_dir} do not match their "
                            f"manifest: {'; '.join(problems)}")
        engine, rate = self._load_engine(self._weights_dir, self._memory_limit_gb)
        mlx_memory.wire(self._wired_gb)
        Decimator(rate, self.sample_rate)           # a rate that cannot be converted fails here
        refused = self._install_voices(engine, self._voices_dir) if self._voices_dir else []
        for line in refused:
            log.warning("tts: an added Caramel voice was refused: %s", line)
        # A quiet added voice is raised by its manifest's fixed gain, before the loudness step.
        self._gains = {name: 10 ** (db / 20)
                       for name, db in caramel_voices.gains(self._voices_dir).items()
                       if name in engine.voices}
        if self._voice not in engine.voices:
            # The voice asked for is gone or refused: Caramel still speaks, in a release voice.
            wanted, self._voice = self._voice, next(iter(engine.voices))
            why = caramel_voices.why(refused, wanted) or f"{wanted}: not a voice of this engine"
            self._voice_note = f"the voice asked for cannot be used ({why}), {self._voice} speaks"
            log.warning("tts: %s", self._voice_note)
        for text in WARM_UP:
            chunks = engine.stream(text, self._voice)
            try:
                for _ in chunks:
                    pass
            finally:
                getattr(chunks, "close", lambda: None)()
        self._engine, self._native_rate, self._voices = engine, rate, frozenset(engine.voices)

    async def _prerender_first_thinking_line(self) -> None:
        """Synthesize the first thinking line using the engine, caching the result.

        This runs on the worker via the same streaming machinery as line() with the same time
        limits, so a stall or failure is handled gracefully. Called once at the end of _load()
        after _ready is True.
        """
        try:
            from app.local.voice.expression import THINKING  # lazy: not at module level
            first_text = next(iter(THINKING.values()))
            voice = self._voice
            spoken = self._pronounce(first_text)
            pcm = await self._synth_line_via_stream(spoken, voice)
            if pcm is not None:
                self._line_cache[(voice, spoken)] = pcm
        except Exception:  # noqa: BLE001 - failure here does not affect readiness
            pass
        # The line arrives a moment before the worker lets go of it. Return only once it has, so
        # the first touch or clause after warm-up does not find the worker busy.
        with contextlib.suppress(Exception):
            await self._worker_free()

    # ---------------------------------------------------------------- speaking

    async def stream(self, text: str):
        # Load-failure exception: Kokoro speaks for the life of this talker.
        if self._load_failed:
            source = self._fallback.stream(text)
            try:
                async for chunk in source:
                    yield chunk
            finally:
                await _close(source)
            return

        # Still loading: wait up to LOAD_WAIT_S then drop the clause.
        if not self._ready:
            if self._loading is None:
                return  # warm() was never called: drop the clause
            try:
                await asyncio.wait_for(asyncio.shield(self._loading), LOAD_WAIT_S)
            except (TimeoutError, asyncio.TimeoutError):
                log.warning("tts: Caramel still loading after %g s, clause dropped", LOAD_WAIT_S)
                return
            except Exception:  # noqa: BLE001 - _load() finished (possibly with failure)
                pass
            if self._load_failed:
                source = self._fallback.stream(text)
                try:
                    async for chunk in source:
                        yield chunk
                finally:
                    await _close(source)
                return
            if not self._ready:
                return  # load ended but not ready: drop

        # submit one job per attempt: the worker streams the engine and hands each chunk to
        # `queue`; loop: wait for the next item at most the chunk timeout and what is left of
        # the clause's time; audio is yielded, the end returns, a failure (or a timeout) sets
        # the stop flag; if no audio was yielded yet, retry once; if the retry also fails, drop
        # the clause; if audio was already yielded, raise ClauseCutOff
        # finally: the stop flag so a close or a cancel stops the worker at its next chunk
        spoken = self._pronounce(text)
        voice_id, _speed = self._get_voice_speed()   # speed is ignored: this voice has one pace
        voice = voice_id if voice_id in self._voices else self._voice
        limit_s = clause_limit_s(spoken)
        loop = asyncio.get_running_loop()

        attempt = 0
        while attempt < 2:
            queue: asyncio.Queue = asyncio.Queue()
            stop = threading.Event()
            self._job = self._worker.submit(self._synthesize_on_worker, spoken, voice, limit_s,
                                            stop, loop, queue)
            deadline = loop.time() + max(self._clause_min_s, 2 * limit_s)
            yielded = False
            failure_reason: str | None = None
            try:
                while True:
                    left = deadline - loop.time()
                    try:
                        kind, item = await asyncio.wait_for(
                            queue.get(), max(0.0, min(self._chunk_timeout_s, left)))
                    except (TimeoutError, asyncio.TimeoutError):
                        stop.set()
                        reason = "the clause ran past its time limit" \
                            if left <= self._chunk_timeout_s \
                            else f"no audio for {self._chunk_timeout_s:g} s"
                        if yielded:
                            log.warning("tts: a Caramel clause was cut off: %s", reason)
                            raise ClauseCutOff(reason) from None
                        failure_reason = reason
                        break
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
                    failure_reason = reason
                    break
            finally:
                stop.set()

            attempt += 1
            if attempt < 2:
                log.warning("tts: Caramel failed on clause (attempt 1), retrying: %s",
                            failure_reason)
            else:
                log.warning("tts: Caramel could not speak a clause, nothing was played for it")

    async def _worker_free(self) -> bool:
        loop = asyncio.get_running_loop()
        until = loop.time() + self._busy_wait_s
        while self._job is not None and not self._job.done() and loop.time() < until:
            await asyncio.sleep(0.01)
        free = self._job is None or self._job.done()
        if not free:
            log.warning("tts: the Caramel worker is still busy, line/fixed returns empty")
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
        gain = np.float32(self._gains.get(voice, 1.0))
        limit = int(limit_s * self.sample_rate)
        emitted, chunks = 0, None
        try:
            chunks = self._engine.stream(spoken, voice)
            for raw in chunks:
                if stop.is_set():
                    return
                pcm = leveller.process(decimator.process(raw) * gain)
                emitted += len(pcm)
                if emitted > limit:
                    emit(_FAILED, f"the clause ran past its length limit of {limit_s:.1f} s")
                    return
                if len(pcm):
                    emit(_AUDIO, pcm)
            if not stop.is_set():
                tail = leveller.process(decimator.flush() * gain)
                if len(tail):
                    emit(_AUDIO, tail)
                emit(_END)
        except Exception as exc:  # noqa: BLE001 - named by type only: its message may hold the words
            emit(_FAILED, f"the engine raised {type(exc).__name__}")
        finally:
            getattr(chunks, "close", lambda: None)()

    async def synthesize(self, text: str) -> np.ndarray:
        # One voice: a line Caramel cannot finish is not said, it is never handed to the
        # fallback. (When Caramel could not load at all, stream() is already the fallback's.)
        try:
            chunks = [chunk async for chunk in self.stream(text)]
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - named by type only
            log.warning("tts: Caramel could not finish a line, nothing was played for it: %s",
                        type(exc).__name__)
            return np.zeros(0, dtype=np.float32)
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32, copy=False)

    def _caramel_voice(self) -> str:
        """The voice to use for a fixed line: the session's voice when it is a Caramel voice,
        else the configured default."""
        voice_id, _ = self._get_voice_speed()
        return voice_id if voice_id in self._voices else self._voice

    async def _synth_line_via_stream(self, spoken: str, voice: str) -> np.ndarray | None:
        """Synthesize a fixed line using the same machinery as stream(), so the same per-chunk
        and per-clause time limits and the busy-worker check all apply.

        Returns the full PCM array when Caramel fully produced it; returns None when the worker
        is busy past the busy-wait, the engine stalls, the clause runs past its limit, the engine
        raises, or the engine makes no audio. None is never cached; the caller returns empty audio.
        """
        if not await self._worker_free():
            return None
        limit_s = clause_limit_s(spoken)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()
        self._job = self._worker.submit(
            self._synthesize_on_worker, spoken, voice, limit_s, stop, loop, queue)
        deadline = loop.time() + max(self._clause_min_s, 2 * limit_s)
        chunks: list[np.ndarray] = []
        try:
            while True:
                left = deadline - loop.time()
                try:
                    kind, item = await asyncio.wait_for(
                        queue.get(), max(0.0, min(self._chunk_timeout_s, left)))
                except TimeoutError:
                    return None
                if kind == _AUDIO:
                    chunks.append(item)
                elif kind == _END:
                    # Empty audio (engine yielded nothing) is a failure: the fallback speaks it.
                    return np.concatenate(chunks).astype(np.float32, copy=False) if chunks \
                        else None
                else:   # _FAILED
                    return None
        finally:
            stop.set()

    async def line(self, text: str) -> np.ndarray:
        """A fixed line the assistant says on its own (a thinking line, a farewell), in the
        Caramel voice. The pronunciation table applies, as it does to replies.

        Cache: in memory, owned by this talker instance, keyed by (voice, spoken_text). A new
        provider, voice or weights revision means a new talker or a new key, so an old clip is
        never served. The cache is filled at warm-up by the host's warm-lines task, so a cache
        hit costs nothing during a turn.

        Load failure (exception): the fallback (Kokoro) speaks it.
        Still loading or any other failure: returns empty audio immediately without Kokoro.
        """
        spoken = self._pronounce(text)
        voice = self._caramel_voice()
        cached = self._line_cache.get((voice, spoken))
        if cached is not None:
            return cached
        if self._load_failed:
            line_fn = getattr(self._fallback, "line", None)
            return await (line_fn(text) if line_fn is not None else self._fallback.fixed(text))
        if not self._ready:
            return np.zeros(0, dtype=np.float32)   # still loading: empty, not Kokoro
        pcm = await self._synth_line_via_stream(spoken, voice)
        if pcm is not None:
            self._line_cache[(voice, spoken)] = pcm
            return pcm
        log.warning("tts: Caramel could not render a fixed line, returning empty audio")
        return np.zeros(0, dtype=np.float32)

    def held(self, text: str) -> np.ndarray | None:
        """A line that `line()` made before, in the voice of this conversation, or None. Never asks the model: for the moment when the
        model is what everybody waits for."""
        return self._line_cache.get((self._caramel_voice(), self._pronounce(text)))

    async def fixed(self, phrase: str) -> np.ndarray:
        """A fixed phrase (cue, refusal), in the Caramel voice. spoken_form is applied only
        (no pronunciation table), matching Kokoro's fixed() behavior: its entries were measured
        on Kokoro and the system voice, not on Caramel for cues.

        Cache: in memory, owned by this talker instance, keyed by (voice, spoken_text). A new
        provider, voice or weights revision means a new talker or a new key, so an old clip is
        never served. The cache is filled at warm-up by the host's warm-lines task.

        Load failure (exception): the fallback (Kokoro) speaks it.
        Still loading or any other failure: returns empty audio immediately without Kokoro.
        """
        spoken = spoken_form(phrase)
        voice = self._caramel_voice()
        cached = self._fixed_cache.get((voice, spoken))
        if cached is not None:
            return cached
        if self._load_failed:
            return await self._fallback.fixed(phrase)
        if not self._ready:
            return np.zeros(0, dtype=np.float32)   # still loading: empty, not Kokoro
        pcm = await self._synth_line_via_stream(spoken, voice)
        if pcm is not None:
            self._fixed_cache[(voice, spoken)] = pcm
            return pcm
        log.warning("tts: Caramel could not render a fixed phrase, returning empty audio")
        return np.zeros(0, dtype=np.float32)

    async def wait_ready(self) -> bool:
        """Wait for the load to end. True when Caramel is the voice, False when it could not
        load (the fallback speaks) or was never asked to."""
        if self._loading is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(self._loading)
        return self._ready

    async def touch(self) -> None:
        """A moment of real work so the model stays in memory between conversations: one short
        clause on the worker, its audio discarded. Skipped while loading and while the worker
        is speaking. Never raises."""
        if not self._ready or (self._job is not None and not self._job.done()):
            return
        try:
            await self._synth_line_via_stream(TOUCH_TEXT, self._voice)
        except Exception as exc:  # noqa: BLE001 - keeping warm must never break a session
            log.debug("tts: the Caramel voice could not be touched: %s", type(exc).__name__)

    def close(self) -> None:
        self._worker.shutdown(wait=False, cancel_futures=True)


async def _close(source) -> None:
    aclose = getattr(source, "aclose", None)
    if aclose is not None:
        await aclose()
