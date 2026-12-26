"""X30: the Caramel-2 talker on a fake engine. No model, no MLX.

The fake engine streams float32 chunks at 48 kHz, 320 ms each, the way the real one does, and
records the thread every call ran on, how many chunks it made and whether its iterator was
closed. The talker is checked at three levels: its own stream, the real device speaker
(PortAudioOut over the AudioEngine with a fake output stream), and the real core reply stage
(speak_reply) with the host's record of what was heard.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from voxscribe.session.ports import ReplyStream, SpokenClause, Talker
from voxscribe.session.stages.reply import speak_reply

from app.local.voice import voice_provider
from app.local.voice.adapters import tts_caramel
from app.local.voice.adapters.audio_portaudio import PortAudioOut
from app.local.voice.adapters.tts_caramel import WARM_UP, CaramelTalker, ClauseCutOff
from app.local.voice.barge_in import HeardReply
from app.local.voice.host import StreamClock
from app.local.voice.speech_dsp import clause_loudness_db

from .fakes import FakeAudioOut, FakeGate, FakeTalker
from .test_barge_in import engine  # noqa: F401 - the AudioEngine on a fake output stream

NATIVE = 48_000
CHUNK = NATIVE * 320 // 1000
WEIGHTS = Path("/nonexistent/caramel-weights")
STALL_BACKSTOP_S = 10.0          # a stalled fake gives up after this, so no test can hang


class FakeEngine:
    voices = {"caramel-2-female": None, "caramel-2-male": None}

    def __init__(self, *, chunks: int = 3, endless: tuple[str, ...] = (), stall_at: int | None = None,
                 raise_at: int | None = None, delay_s: float = 0.0, block_s: float = 0.0,
                 audio=None) -> None:
        self.chunks, self.endless = chunks, endless
        self.stall_at, self.raise_at = stall_at, raise_at
        self.delay_s, self.block_s = delay_s, block_s
        self.audio = audio                       # text -> whole clause at 48 kHz, when given
        self.release = threading.Event()         # ends a stall
        self.threads: set[str] = set()
        self.texts: list[str] = []
        self.voices_used: list[str] = []
        self.produced = 0
        self.closed = 0

    def stream(self, text: str, voice: str):
        self.threads.add(threading.current_thread().name)
        self.texts.append(text)
        self.voices_used.append(voice)
        return _Chunks(self, self._chunks(text))

    def _chunks(self, text: str):
        # The first thinking line is synthesized exactly once by _prerender_first_thinking_line
        # during warm().  Skip stalls and raises for that one call (count == 1 since stream()
        # has just appended the text) exactly as we do for the canonical WARM_UP texts.
        # Subsequent calls for that same text (from line() after warm-up) are real and must
        # exercise the configured stall / raise behaviour.
        from voxscribe.tts.spoken_form import spoken_form as _sf

        from app.local.voice.expression import THINKING
        _first_thinking_spoken = _sf(next(iter(THINKING.values())))
        is_first_thinking_prerender = (
            text == _first_thinking_spoken and self.texts.count(text) == 1
        )
        warm_up = text in WARM_UP or is_first_thinking_prerender
        pieces = None
        if self.audio is not None and not warm_up:
            whole = self.audio(text)
            pieces = [whole[i:i + CHUNK] for i in range(0, len(whole), CHUNK)]
        i = 0
        while text in self.endless or i < (len(pieces) if pieces else self.chunks):
            self.threads.add(threading.current_thread().name)
            if not warm_up and i == self.stall_at:
                self.release.wait(STALL_BACKSTOP_S)
            if not warm_up and i == self.raise_at:
                raise RuntimeError("engine fault injected")
            if self.delay_s:
                time.sleep(self.delay_s)
            if self.block_s and not warm_up:
                time.sleep(self.block_s)         # holds the worker thread, as MLX does
            self.produced += 1
            yield pieces[i] if pieces else np.full(CHUNK, 0.05, np.float32)
            i += 1


class _Chunks:
    """The engine's iterator. Only an explicit close() counts as closed: a generator dropped
    part way is also closed by the garbage collector, which this must not mistake for it."""

    def __init__(self, owner: FakeEngine, inner) -> None:
        self._engine, self._inner = owner, inner

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._inner)

    def close(self) -> None:
        self._engine.closed += 1
        self._inner.close()


class Loader:
    def __init__(self, fake: FakeEngine, *, raises: Exception | None = None,
                 gate: threading.Event | None = None) -> None:
        self.engine, self.raises, self.gate = fake, raises, gate
        self.threads: list[str] = []

    def __call__(self, folder: Path, memory_limit_gb: float):
        self.threads.append(threading.current_thread().name)
        if self.gate is not None:
            self.gate.wait(STALL_BACKSTOP_S)
        if self.raises is not None:
            raise self.raises
        return self.engine, NATIVE


@pytest.fixture
def made():
    """Every talker and engine a test makes, closed and released at the end."""
    talkers: list[CaramelTalker] = []
    engines: list[FakeEngine] = []
    yield SimpleNamespace(talkers=talkers, engines=engines)
    for e in engines:
        e.release.set()
    for t in talkers:
        t.close()


def _talker(made, fake: FakeEngine | None = None, *, loader: Loader | None = None,
            fallback=None, check=lambda folder: [], statuses: list | None = None,
            **kw) -> tuple[CaramelTalker, FakeEngine, Loader, FakeTalker]:
    fake = fake or FakeEngine()
    loader = loader or Loader(fake)
    fallback = fallback or FakeTalker()
    talker = CaramelTalker(
        weights_dir=WEIGHTS, fallback=fallback, voice="caramel-2-female", memory_limit_gb=6.0,
        load_engine=loader, check_weights=check,
        on_status=(lambda *s: statuses.append(s)) if statuses is not None else None, **kw)
    made.talkers.append(talker)
    made.engines.append(fake)
    return talker, fake, loader, fallback


async def _idle(talker: CaramelTalker) -> None:
    """Waits until the talker's worker has finished its last job. warm() returns when the last
    warm-up line has arrived, which is just before the worker closes that line's stream; a count
    read in that gap is one short."""
    await _until(lambda: talker._job is None or talker._job.done())


async def _all(stream) -> list[np.ndarray]:
    return [chunk async for chunk in stream]


async def _sentences(*items: str):
    for s in items:
        yield s


async def _no_tools():
    return []


async def _reply(talker, *clauses: str) -> HeardReply:
    """The real reply stage, with the host's record of what was heard (HeardReply)."""
    clock = StreamClock(mono=lambda: 0)
    heard = HeardReply(clock)
    out = FakeAudioOut()                 # asserts every chunk is at 24 kHz
    await speak_reply(ReplyStream(sentences=heard.sentences(_sentences(*clauses))),
                      gate=heard.gate(FakeGate()), talker=talker,
                      audio_out=heard.audio_out(out), clock=clock, user_text="x",
                      session_tools=_no_tools)
    return heard


async def _until(cond, timeout_s: float = 3.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.005)


# ── 1: audio reaches playback at 24 kHz ──────────────────────────────────────


async def test_with_caramel_selected_audio_reaches_playback_at_24khz(made, engine, monkeypatch):  # noqa: F811
    fake = FakeEngine(chunks=3)
    made.engines.append(fake)
    monkeypatch.setattr(voice_provider, "preflight", lambda settings: "")
    monkeypatch.setattr(tts_caramel, "_load_caramel", Loader(fake))
    monkeypatch.setattr(tts_caramel, "_check_weights", lambda folder: [])
    voice_provider.reset()
    settings = SimpleNamespace(voice_provider="caramel", caramel_weights_dir=str(WEIGHTS),
                               caramel_voice="caramel-2-female", caramel_memory_limit_gb=4.0)
    talker = voice_provider.build_talker(settings, get_voice_speed=None, voice_text=None)
    made.talkers.append(talker)
    assert isinstance(talker, CaramelTalker) and isinstance(talker, Talker)
    assert talker.sample_rate == 24_000
    await talker.warm()

    chunks = await _all(talker.stream("Hello there."))
    assert sum(len(c) for c in chunks) == 3 * CHUNK // 2        # 48 kHz in, half as long out

    await engine.start()
    try:
        heard: list[str] = []
        await PortAudioOut(engine).play_clause(
            SpokenClause(text="Hello there.", audio=talker.stream("Hello there."),
                         sample_rate=talker.sample_rate),
            on_played=lambda: heard.append("Hello there."))
        await _until(lambda: heard == ["Hello there."])
        assert sum(engine._playback_stream.writes) >= 3 * CHUNK // 2
    finally:
        await engine.stop()
    voice_provider.reset()


async def test_warm_returns_with_the_worker_idle(made, monkeypatch):
    """warm() returned as the last warm-up line arrived, just before the worker closed that
    line's stream. A keep-warm touch made in that gap found the worker busy and did nothing."""
    close = _Chunks.close

    def slow_close(self) -> None:
        time.sleep(0.05)                 # a loaded machine: the worker is slow to let go
        close(self)

    monkeypatch.setattr(_Chunks, "close", slow_close)
    talker, fake, _, _ = _talker(made)
    await talker.warm()
    assert talker._job is None or talker._job.done()
    assert fake.closed == len(WARM_UP) + 1          # the warm-up texts and the first thinking line
    before = len(fake.texts)
    await talker.touch()
    assert len(fake.texts) == before + 1            # the touch ran: the worker was free


# ── 2: a clause that never stops is cut off at its length limit ──────────────


async def test_a_clause_that_never_stops_is_cut_off_and_not_heard(made):
    never = "This one never ends."
    talker, fake, _, _ = _talker(made, FakeEngine(endless=(never,)))
    await talker.warm()
    await _idle(talker)
    closed = fake.closed

    with pytest.raises(ClauseCutOff):
        await _all(talker.stream(never))
    await _until(lambda: talker._job.done())
    assert fake.closed == closed + 1
    limit_chunks = tts_caramel.clause_limit_s(never) / 0.32
    # warm-up synthesizes len(WARM_UP) texts plus the first thinking line, each 3 chunks.
    assert fake.produced - 3 * (len(WARM_UP) + 1) <= limit_chunks + 2

    heard = await _reply(talker, never, "This one is fine.")
    assert heard.released == [never, "This one is fine."]
    assert heard.played_clauses == ["This one is fine."]


# ── 3: a stall ───────────────────────────────────────────────────────────────


async def test_a_stall_after_the_first_chunk_is_cut_by_the_chunk_timeout(made):
    talker, fake, _, fallback = _talker(made, FakeEngine(stall_at=1), chunk_timeout_s=0.2,
                                        busy_wait_s=0.05)
    await talker.warm()

    # Release the stall shortly after the first clause is cut off so the second clause
    # can run on the worker without waiting for the full STALL_BACKSTOP_S.
    async def release_stall():
        await asyncio.sleep(0.3)
        fake.release.set()

    asyncio.create_task(release_stall())
    heard = await _reply(talker, "This one stalls.", "Next one.")
    assert heard.played_clauses == ["Next one."]    # second clause ran on Caramel
    assert fallback.synthesized == []               # Kokoro was not asked


async def test_a_stall_before_the_first_chunk_is_retried_and_caramel_speaks(made):
    """A stall before any audio triggers a retry; if the stall clears before the second
    attempt the clause succeeds on Caramel -- Kokoro is never asked."""
    talker, fake, _, fallback = _talker(made, FakeEngine(stall_at=0), chunk_timeout_s=0.1)
    await talker.warm()

    # Release the stall after the first attempt times out so the retry can run.
    async def release_after_first_timeout():
        await asyncio.sleep(0.15)   # wait for the first 0.1 s timeout to fire
        fake.release.set()          # unblock the worker; second attempt runs without stall

    asyncio.create_task(release_after_first_timeout())
    heard = await _reply(talker, "This one stalls.")
    assert heard.played_clauses == ["This one stalls."]   # retry succeeded on Caramel
    assert fallback.synthesized == []                      # Kokoro was never asked


# ── 4: the engine raises ─────────────────────────────────────────────────────


async def test_a_clause_caramel_cannot_speak_is_dropped_after_one_retry(made):
    """An engine error before any audio triggers one retry; if both attempts fail the
    clause is dropped -- Kokoro is never asked."""
    talker, fake, _, fallback = _talker(made, FakeEngine(raise_at=0))
    await talker.warm()
    chunks = await _all(talker.stream("Broken."))
    assert chunks == []                             # dropped: no audio from two failed attempts
    assert fallback.synthesized == []               # Kokoro was not asked
    assert fake.texts.count("Broken.") == 2         # engine was asked twice


async def test_an_engine_error_after_audio_cuts_the_clause_off(made):
    talker, fake, _, fallback = _talker(made, FakeEngine(raise_at=1))
    await talker.warm()
    with pytest.raises(ClauseCutOff):
        await _all(talker.stream("Broken later."))
    assert fallback.synthesized == []
    heard = await _reply(talker, "Broken later.", "Fine.")
    assert heard.played_clauses == []                # "Fine." also breaks at its second chunk


# ── 5, 6: a voice that cannot load leaves the fallback speaking ──────────────


async def test_weights_that_do_not_match_keep_the_fallback_and_never_load(made):
    statuses: list = []
    talker, fake, loader, fallback = _talker(
        made, check=lambda folder: ["model.safetensors: checksum differs from the manifest"],
        statuses=statuses)
    await talker.warm()
    assert loader.threads == []
    assert talker.status.active == "kokoro" and "model.safetensors" in talker.status.reason
    assert statuses[-1][0] == "kokoro" and "model.safetensors" in statuses[-1][2]
    await _all(talker.stream("Hello."))
    assert fallback.synthesized == ["Hello."] and fake.texts == []


async def test_mlx_absent_leaves_the_fallback_and_warm_does_not_raise(made):
    talker, fake, loader, fallback = _talker(
        made, loader=Loader(FakeEngine(), raises=ImportError("No module named 'mlx'")))
    await talker.warm()                              # does not raise
    assert talker.status.active == "kokoro"
    assert "ImportError" in talker.status.reason and "mlx" in talker.status.reason
    await _all(talker.stream("Hello."))
    assert fallback.synthesized == ["Hello."]


# ── 7, 8: loaded at warm-up, never in a turn ─────────────────────────────────


async def test_a_clause_before_warm_up_is_dropped_and_loads_nothing(made):
    gate = threading.Event()
    fake = FakeEngine()
    talker, _, loader, fallback = _talker(made, fake, loader=Loader(fake, gate=gate))

    # Before warm() is called: no loading has started, the clause is dropped immediately.
    chunks = await _all(talker.stream("Too early."))
    assert chunks == [] and loader.threads == [] and fallback.synthesized == []

    # During loading: the clause waits for the engine to become ready, then Caramel speaks it.
    warming = asyncio.create_task(talker.warm())
    await _until(lambda: loader.threads)             # loading started, not finished

    still_loading_task = asyncio.create_task(_all(talker.stream("Still loading.")))
    await asyncio.sleep(0.01)                        # let the task start waiting
    gate.set()                                       # allow loading to complete

    still_chunks = await still_loading_task
    await warming
    assert len(still_chunks) > 0                     # Caramel spoke "Still loading."
    assert fallback.synthesized == []                # Kokoro was never asked
    assert len(loader.threads) == 1 and talker.status.active == "caramel"


async def test_warm_up_loads_once_with_a_short_and_a_long_clause(made):
    from voxscribe.tts.spoken_form import spoken_form

    from app.local.voice.expression import THINKING
    statuses: list = []
    talker, fake, loader, _ = _talker(made, statuses=statuses)
    await talker.warm()
    first_thinking = spoken_form(next(iter(THINKING.values())))
    expected_texts = list(WARM_UP) + [first_thinking]
    assert len(loader.threads) == 1 and fake.texts == expected_texts
    assert len(WARM_UP[0].split()) <= 2 and len(WARM_UP[1].split()) >= 12
    assert statuses == [("caramel", "caramel-2-female", "")]
    assert talker.status.active == "caramel" and talker.status.reason == ""
    # The first thinking line must be in the cache after warm-up.
    assert ("caramel-2-female", first_thinking) in talker._line_cache
    await talker.warm()
    assert len(loader.threads) == 1 and fake.texts == expected_texts   # second warm: nothing new


# ── 9: one worker thread, never the event loop ───────────────────────────────


async def test_every_engine_call_runs_on_the_one_caramel_thread(made):
    checked: list[str] = []

    def check(folder):
        checked.append(threading.current_thread().name)
        return []

    talker, fake, loader, _ = _talker(made, check=check)
    await talker.warm()
    await _all(talker.stream("Hello there."))
    threads = set(checked) | set(loader.threads) | fake.threads
    assert len(threads) == 1
    (name,) = threads
    assert name.startswith("caramel") and name != threading.current_thread().name


# ── 10: closing the stream stops the engine within one chunk ─────────────────


async def test_closing_the_stream_mid_clause_stops_the_engine_within_one_chunk(made):
    endless = "Keep talking."
    talker, fake, _, _ = _talker(made, FakeEngine(endless=(endless,), delay_s=0.02))
    await talker.warm()
    await _idle(talker)
    closed = fake.closed
    stream = talker.stream(endless)
    await stream.__anext__()
    await stream.__anext__()
    await stream.aclose()
    at_close = fake.produced
    await _until(lambda: talker._job.done())
    assert fake.produced - at_close <= 1
    assert fake.closed == closed + 1


# ── 11: the event loop is not blocked ────────────────────────────────────────


async def test_the_event_loop_is_not_blocked_while_a_clause_streams(made):
    talker, fake, _, _ = _talker(made, FakeEngine(chunks=12, block_s=0.05))
    await talker.warm()
    worst, done = 0.0, False

    async def ticker():
        nonlocal worst
        last = time.perf_counter()
        while not done:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            worst = max(worst, now - last)
            last = now

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.02)
    chunks = await _all(talker.stream("A clause that takes a while to say."))
    done = True
    await tick
    assert len(chunks) >= 12
    assert worst < 0.020, f"worst event-loop gap {worst * 1000:.1f} ms"


# ── 12: loudness ─────────────────────────────────────────────────────────────


def _bursts(level_db: float, seed: int, seconds: float = 2.4) -> np.ndarray:
    """Speech-like noise at 48 kHz: 200 ms syllables, 100 ms pauses."""
    rng = np.random.default_rng(seed)
    n = int(seconds * NATIVE)
    envelope = np.zeros(n)
    on, period = int(0.2 * NATIVE), int(0.3 * NATIVE)
    for start in range(0, n - on, period):
        envelope[start:start + on] = np.hanning(on)
    pcm = rng.standard_normal(n) * envelope
    pcm *= 10 ** (level_db / 20) / np.sqrt(np.mean(pcm[envelope > 0.5] ** 2))
    return pcm.astype(np.float32)


async def test_two_clauses_12_db_apart_come_out_within_3_db(made):
    clauses = {"Quiet clause here.": _bursts(-32.0, seed=1), "Loud clause here.": _bursts(-20.0, seed=2)}
    raw = [clause_loudness_db(pcm, NATIVE) for pcm in clauses.values()]
    assert abs(raw[1] - raw[0] - 12.0) < 1.0
    talker, _, _, _ = _talker(made, FakeEngine(audio=clauses.__getitem__))
    await talker.warm()
    out = [clause_loudness_db(np.concatenate(await _all(talker.stream(text))), 24_000)
           for text in clauses]
    assert abs(out[0] - out[1]) < 3.0


# ── 13: voice and pronunciation ──────────────────────────────────────────────


async def test_the_sessions_voice_is_used_when_the_engine_has_it(made):
    voice = ["caramel-2-male", 1.0]
    talker, fake, _, _ = _talker(made, get_voice_speed=lambda: tuple(voice),
                                 pronounce=lambda text: text.replace("Vox", "Box"))
    await talker.warm()
    await _all(talker.stream("Hello."))
    assert fake.voices_used[-1] == "caramel-2-male"
    voice[:] = ["af_heart", 1.3]                     # a stored Kokoro voice
    await _all(talker.stream("Hello."))
    assert fake.voices_used[-1] == "caramel-2-female"

    heard = await _reply(talker, "I am Vox.")
    assert fake.texts[-1] == "I am Box."
    assert heard.played_clauses == ["I am Vox."]


# ── the rest of the Talker contract ──────────────────────────────────────────


async def test_synthesize_is_the_streamed_clause_and_a_cut_off_line_is_not_said(made):
    talker, fake, _, fallback = _talker(made, FakeEngine(chunks=2))
    await talker.warm()
    pcm = await talker.synthesize("Hello.")
    assert len(pcm) == 2 * CHUNK // 2 and fallback.synthesized == []

    # One voice (owner decision 2026-12-26): a line Caramel cannot finish is not said. It used
    # to be handed whole to the fallback, which was a second voice in the same conversation.
    broken, _, _, fallback2 = _talker(made, FakeEngine(raise_at=1))
    await broken.warm()
    pcm = await broken.synthesize("Hello.")
    assert len(pcm) == 0
    assert fallback2.synthesized == [] and fallback2.fixed_phrases == []


async def test_fixed_phrases_and_lines_are_spoken_by_caramel(made):
    # fixed() and line() now use the Caramel engine (not the fallback). The fallback is only
    # used when Caramel is not ready or synthesis fails.
    talker, fake, _, fallback = _talker(made)
    await talker.warm()
    texts_before = len(fake.texts)
    await talker.fixed("One moment.")
    await talker.line("Let me think.")
    assert fallback.fixed_phrases == []             # fallback not used when Caramel is ready
    assert fake.texts[texts_before:] == ["One moment.", "Let me think."]
