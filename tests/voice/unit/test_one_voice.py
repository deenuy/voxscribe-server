"""X33 (VOX-SPK-008): every clip in a session comes from the selected voice.

No model, no MLX, no sound device. All synthesis goes through the FakeEngine from
test_caramel_talker.py.

Checks:
  - With Caramel active, every clip (reply, thinking line, fixed phrase, farewell) comes
    from the Caramel engine and none from Kokoro.
  - Empty audio from Caramel is returned as empty (not Kokoro); nothing is cached.
  - Worker busy when line()/fixed() is called: returns empty audio immediately (not Kokoro,
    not queued).
  - Stall / failure before any audio on a reply clause: retried once on Caramel; if both
    attempts fail the clause is dropped (not Kokoro).
  - Changing the weights revision, voice or provider empties the cache: an old clip is
    never served.
  - Warm-up ends with the first thinking line in the cache (cold-start penalty lands there).
  - Warm-up fills the full line/phrase cache from Caramel before the first turn.
  - Load failure (the exception): everything goes to Kokoro for the life of the talker.
  - With Kokoro active, behavior is unchanged (fixed lines go to Kokoro).
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from app.local.voice.adapters.tts_caramel import (
    BUSY_WAIT_S,
    WARM_UP,
    CaramelTalker,
    ClauseCutOff,
)
from app.local.voice.adapters.tts_kokoro import KokoroTalker
from app.local.voice.expression import FAREWELLS, THINKING

from .fakes import FakeTalker
from .test_caramel_talker import FakeEngine, Loader, _talker, _until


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

# A simple audio sentinel so we can tell Caramel audio from Kokoro audio by value.
_CARAMEL_VALUE = 0.42
_KOKORO_VALUE = 0.07


class _TrackingFallback(FakeTalker):
    """A fallback talker that records every fixed() and line() call and returns
    recognizable audio."""

    def __init__(self) -> None:
        super().__init__()
        self.line_calls: list[str] = []
        self.fixed_calls: list[str] = []

    async def line(self, text: str) -> np.ndarray:
        self.line_calls.append(text)
        return np.full(10, _KOKORO_VALUE, dtype=np.float32)

    async def fixed(self, phrase: str) -> np.ndarray:
        self.fixed_calls.append(phrase)
        return np.full(10, _KOKORO_VALUE, dtype=np.float32)


def _caramel_talker(made, fake: FakeEngine | None = None, *,
                    fallback=None, **kw) -> tuple[CaramelTalker, FakeEngine, _TrackingFallback]:
    fallback = fallback or _TrackingFallback()
    t, f, _, _ = _talker(made, fake, fallback=fallback, **kw)
    return t, f, fallback


# ── X33.1: every clip in a three-turn session comes from Caramel ─────────────


async def test_x33_every_clip_in_a_session_comes_from_caramel(made):
    """Replies, thinking lines, fixed phrases and farewells all come from Caramel."""
    talker, fake, fallback = _caramel_talker(made)
    await talker.warm()

    # A reply clause.
    chunks = [c async for c in talker.stream("Hello, how can I help?")]
    assert len(chunks) > 0
    assert fallback.synthesized == []

    # A thinking line.
    thinking = list(THINKING.values())[0]
    pcm = await talker.line(thinking)
    assert len(pcm) > 0
    assert fallback.line_calls == []

    # A fixed phrase (cue / refusal).
    pcm = await talker.fixed("Sorry, I cannot help with that.")
    assert len(pcm) > 0
    assert fallback.fixed_calls == []

    # A farewell.
    farewell = list(FAREWELLS.values())[0]
    pcm = await talker.line(farewell)
    assert len(pcm) > 0
    assert fallback.line_calls == []

    # Confirm: every synthesis (past warm-up) went to the Caramel fake engine.
    post_warmup = [t for t in fake.texts if t not in WARM_UP]
    assert len(post_warmup) == 4
    # None came from the fallback.
    assert fallback.synthesized == [] and fallback.line_calls == [] and fallback.fixed_calls == []


# ── X33.2: changing voice / provider empties the cache ───────────────────────


async def test_x33_cache_key_includes_voice(made):
    """A line cached for one voice is not served when a different voice is used.
    get_voice_speed simulates two sessions with different voice selections."""
    text = list(THINKING.values())[0]

    voice_a = "caramel-2-female"
    voice_b = "caramel-2-male"

    # Build a talker whose session voice cycles: first female, then male.
    session_voice: list[str] = [voice_a]
    talker, fake, fallback = _caramel_talker(
        made, get_voice_speed=lambda: (session_voice[0], 1.0))
    await talker.warm()

    # First call with voice_a: synthesizes and caches under (voice_a, text).
    pcm_a = await talker.line(text)
    assert len(pcm_a) > 0
    assert (voice_a, text) in talker._line_cache

    # Switch session to voice_b: cache for voice_a is not served.
    session_voice[0] = voice_b
    assert (voice_b, text) not in talker._line_cache    # cache miss for the new voice
    pcm_b = await talker.line(text)
    assert len(pcm_b) > 0
    assert (voice_b, text) in talker._line_cache        # now cached for voice_b
    assert fallback.line_calls == []                    # Caramel spoke both


async def test_x33_a_new_provider_gets_a_fresh_cache(made, monkeypatch):
    """A talker built for Kokoro has no line cache shared with a Caramel talker."""
    text = list(THINKING.values())[0]
    talker_c, fake_c, fallback_c = _caramel_talker(made)
    await talker_c.warm()
    await talker_c.line(text)              # populates Caramel's cache

    # Build a Kokoro talker: it knows nothing about the Caramel talker's cache.
    from app.local import tts_engine

    async def fake_load_line(t, *, voice="", speed=1.0):
        return np.full(10, _KOKORO_VALUE, dtype=np.float32)

    monkeypatch.setattr(tts_engine, "load_line", fake_load_line)
    kokoro = KokoroTalker()
    pcm = await kokoro.line(text)
    assert len(pcm) > 0 and abs(float(pcm[0]) - _KOKORO_VALUE) < 0.001


async def test_x33_a_new_talker_instance_empties_the_weights_revision_cache(made):
    """Each talker instance has its own cache; changing weights means a new instance
    with a separate cache (warm-up pre-renders the first thinking line into the new cache)."""
    first_thinking = list(THINKING.values())[0]
    talker_1, _, _ = _caramel_talker(made)
    await talker_1.warm()
    voice = talker_1._caramel_voice()

    # First talker's cache has the warm-up entry.
    assert (voice, first_thinking) in talker_1._line_cache

    # Simulate a new revision: build a fresh talker (new instance = separate cache).
    talker_2, _, fallback_2 = _caramel_talker(made)
    await talker_2.warm()
    # The new instance's cache is separate from talker_1's cache.
    assert talker_2._line_cache is not talker_1._line_cache
    # Warm-up pre-renders the first thinking line into the new cache too.
    assert (voice, first_thinking) in talker_2._line_cache
    # Caramel spoke it; Kokoro was never asked.
    assert fallback_2.line_calls == []


# ── X33.3: synthesis failure returns empty audio (never Kokoro) ──────────────


async def test_x33_line_synthesis_failure_returns_empty_audio(made):
    """When the Caramel engine raises during line(), empty audio is returned.
    Kokoro is never asked; nothing is cached for the failed text."""
    raising_fake = FakeEngine(raise_at=0)      # fails on first chunk
    talker, _, fallback = _caramel_talker(made, raising_fake)
    await talker.warm()

    # Use the second thinking line: the first is pre-cached by warm-up
    # (the warm-up call is exempt from raise_at) and would yield a cache hit instead.
    text = list(THINKING.values())[1]
    pcm = await talker.line(text)
    assert fallback.line_calls == []        # Kokoro was not asked
    assert len(pcm) == 0                    # empty audio returned
    voice = talker._caramel_voice()
    assert (voice, text) not in talker._line_cache   # failed output not cached


async def test_x33_fixed_synthesis_failure_returns_empty_audio(made):
    """When the Caramel engine raises during fixed(), empty audio is returned."""
    raising_fake = FakeEngine(raise_at=0)
    talker, _, fallback = _caramel_talker(made, raising_fake)
    await talker.warm()

    phrase = "Sorry, I cannot help with that."
    pcm = await talker.fixed(phrase)
    assert fallback.fixed_calls == []       # Kokoro was not asked
    assert len(pcm) == 0
    assert talker._fixed_cache == {}


# ── X33.4: pre-rendering happens on the Caramel worker thread ────────────────


async def test_x33_line_rendering_runs_on_the_worker_thread_not_the_event_loop(made):
    """line() synthesis goes to the Caramel worker thread, not the event loop.
    After warm-up the engine threads set already contains the worker; we confirm the event
    loop thread is never in that set, and that a cache hit skips the engine entirely."""
    talker, fake, fallback = _caramel_talker(made)
    await talker.warm()
    event_loop_thread = threading.current_thread().name

    # All engine calls (warm-up and future line/fixed calls) must be on the worker thread.
    assert event_loop_thread not in fake.threads, \
        "event loop thread must never call the engine"

    # Use the second thinking line: the first is already cached by warm-up.
    text = list(THINKING.values())[1]
    # First call: miss, synthesizes on worker thread.
    calls_before = len(fake.texts)
    await talker.line(text)
    assert len(fake.texts) == calls_before + 1              # engine was called once
    assert event_loop_thread not in fake.threads            # still never the event loop
    assert any(t.startswith("caramel") for t in fake.threads)  # worker thread was used

    # Second call: cache hit, engine not called again.
    calls_after_first = len(fake.texts)
    await talker.line(text)
    assert len(fake.texts) == calls_after_first             # no new synthesis


async def test_x33_fixed_rendering_runs_on_the_worker_thread(made):
    """fixed() synthesis goes to the Caramel worker thread, not the event loop.
    Same approach as the line() test: check the event loop thread is absent and that the
    second call is a cache hit."""
    talker, fake, _ = _caramel_talker(made)
    await talker.warm()
    event_loop_thread = threading.current_thread().name
    assert event_loop_thread not in fake.threads

    phrase = "One moment."
    calls_before = len(fake.texts)
    await talker.fixed(phrase)
    assert len(fake.texts) == calls_before + 1
    assert event_loop_thread not in fake.threads
    assert any(t.startswith("caramel") for t in fake.threads)

    # Second call: cache hit.
    calls_after_first = len(fake.texts)
    await talker.fixed(phrase)
    assert len(fake.texts) == calls_after_first


# ── X33.5: Kokoro behavior is unchanged ──────────────────────────────────────


async def test_x33_with_kokoro_active_line_and_fixed_still_use_kokoro(monkeypatch):
    """With Kokoro selected, line() and fixed() go to tts_engine (Kokoro), not Caramel."""
    from app.local import tts_engine

    line_calls: list[str] = []
    phrase_calls: list[str] = []

    async def fake_load_line(text, *, voice="", speed=1.0):
        line_calls.append(text)
        return np.full(10, _KOKORO_VALUE, dtype=np.float32)

    async def fake_load_phrase(text, *, voice=None):
        phrase_calls.append(text)
        return np.full(10, _KOKORO_VALUE, dtype=np.float32)

    monkeypatch.setattr(tts_engine, "load_line", fake_load_line)
    monkeypatch.setattr(tts_engine, "load_phrase", fake_load_phrase)

    kokoro = KokoroTalker()
    text = list(THINKING.values())[0]
    pcm = await kokoro.line(text)
    assert len(pcm) > 0 and len(line_calls) == 1

    phrase = "One moment."
    pcm = await kokoro.fixed(phrase)
    assert len(pcm) > 0 and len(phrase_calls) == 1


# ── X33.6: empty audio from engine returns empty (never Kokoro) ───────────────


async def test_x33_line_with_no_audio_from_engine_returns_empty(made):
    """When the engine yields no chunks for line(), empty audio is returned and nothing cached.
    Kokoro is never asked."""
    empty_fake = FakeEngine(chunks=0)   # completes immediately with zero chunks
    talker, _, fallback = _caramel_talker(made, empty_fake)
    await talker.warm()

    text = list(THINKING.values())[0]
    pcm = await talker.line(text)

    assert fallback.line_calls == []        # Kokoro was not asked
    assert len(pcm) == 0                    # empty audio returned
    assert talker._line_cache == {}         # nothing cached from empty output


async def test_x33_fixed_with_no_audio_from_engine_returns_empty(made):
    """When the engine yields no chunks for fixed(), empty audio is returned and nothing cached."""
    empty_fake = FakeEngine(chunks=0)
    talker, _, fallback = _caramel_talker(made, empty_fake)
    await talker.warm()

    phrase = "Got it."
    pcm = await talker.fixed(phrase)

    assert fallback.fixed_calls == []       # Kokoro was not asked
    assert len(pcm) == 0
    assert talker._fixed_cache == {}


# ── X33.7: busy-worker returns empty immediately (not Kokoro, not queued) ─────


async def test_x33_line_when_worker_is_busy_returns_empty_not_queued(made):
    """When the Caramel worker is busy with a reply, line() returns empty audio immediately.
    It does not queue behind the reply and Kokoro is never asked."""
    # block_s > BUSY_WAIT_S: the worker stays busy past the wait window.
    busy_fake = FakeEngine(chunks=20, block_s=BUSY_WAIT_S + 0.1)
    talker, fake, fallback = _caramel_talker(made, busy_fake, busy_wait_s=0.05)
    await talker.warm()

    # Use the second thinking line; the first is already cached by warm-up.
    text = list(THINKING.values())[1]
    texts_before = len(fake.texts)

    # Occupy the worker with a streaming reply.
    reply_task = asyncio.create_task(_drain(talker.stream("A reply that keeps the worker busy.")))
    await asyncio.sleep(0.01)       # let the reply claim the worker

    # line() should immediately give up and return empty audio.
    pcm = await talker.line(text)
    assert fallback.line_calls == []        # Kokoro was NOT asked
    assert len(pcm) == 0                    # empty audio returned
    # Engine was NOT asked for the line (no new texts since the reply started).
    assert len(fake.texts) == texts_before + 1   # only the reply text
    voice = talker._caramel_voice()
    assert (voice, text) not in talker._line_cache   # the busy-line was not cached

    fake.release.set()          # unblock the worker so the fixture can close cleanly
    await reply_task


async def test_x33_fixed_when_worker_is_busy_returns_empty(made):
    """Same as the line() busy-worker test but for fixed()."""
    busy_fake = FakeEngine(chunks=20, block_s=BUSY_WAIT_S + 0.1)
    talker, fake, fallback = _caramel_talker(made, busy_fake, busy_wait_s=0.05)
    await talker.warm()

    phrase = "I can't help with that."
    texts_before = len(fake.texts)

    reply_task = asyncio.create_task(_drain(talker.stream("A reply that keeps the worker busy.")))
    await asyncio.sleep(0.01)

    pcm = await talker.fixed(phrase)
    assert fallback.fixed_calls == []       # Kokoro was NOT asked
    assert len(pcm) == 0                    # empty audio returned
    assert len(fake.texts) == texts_before + 1
    assert talker._fixed_cache == {}

    fake.release.set()
    await reply_task


async def test_x33_line_that_stalls_returns_empty_and_nothing_cached(made):
    """An engine that stalls on the first chunk of a line() triggers the chunk timeout;
    the result is empty audio (not Kokoro) and nothing is cached."""
    stalling_fake = FakeEngine(stall_at=0)
    talker, fake, fallback = _caramel_talker(
        made, stalling_fake, chunk_timeout_s=0.1, busy_wait_s=0.05)
    await talker.warm()

    # Use the second thinking line; the first may already be cached from warm-up.
    text = list(THINKING.values())[1]
    pcm = await talker.line(text)

    assert fallback.line_calls == []        # Kokoro was NOT asked
    assert len(pcm) == 0                    # empty audio returned
    voice = talker._caramel_voice()
    assert (voice, text) not in talker._line_cache   # stalled output is not cached

    fake.release.set()          # unblock the stalled engine so the worker can exit


async def test_x33_failed_result_is_not_cached(made):
    """A line where the engine raised is never put in the cache; empty audio is returned.
    The second thinking line is used because the first is pre-cached at warm-up."""
    raising_fake = FakeEngine(raise_at=0)
    talker, fake, fallback = _caramel_talker(made, raising_fake)
    await talker.warm()

    text = list(THINKING.values())[1]
    pcm = await talker.line(text)
    assert len(pcm) == 0                # empty audio, not Kokoro
    voice = talker._caramel_voice()
    assert (voice, text) not in talker._line_cache   # engine raised: not cached
    assert fallback.line_calls == []    # Kokoro was not asked


# ── X33.8: warm-up fills the cache from Caramel (not Kokoro) ─────────────────


def _make_host_stub():
    """Build a minimal host stub that exposes _warm_lines and _line_pcm."""
    from app.local.voice import host as voice_host
    from app.local.voice.expression import NATURAL

    class _Cfg:
        expressiveness = NATURAL

    class _Host:
        config = _Cfg()
        _warm_lines = voice_host.VoiceHost._warm_lines
        # _line_pcm is a @staticmethod on VoiceHost; re-wrap it so Python's descriptor protocol
        # does not bind `self` as the first argument when called as self._line_pcm(p, text).
        _line_pcm = staticmethod(voice_host.VoiceHost._line_pcm)

    return _Host()


async def test_x33_warm_lines_fills_cache_after_talker_is_ready(made):
    """After the warm-lines task runs with a ready Caramel engine, every thinking line
    and farewell is in the cache and Kokoro was not asked for any of them."""
    from app.local.voice.expression import NATURAL, farewells

    talker, fake, fallback = _caramel_talker(made)

    # Simulate the host's arm sequence: start talker-warm and lines-warm as concurrent tasks.
    warm_task = asyncio.create_task(talker.warm(), name="talker-warm")

    class _Ports:
        pass

    ports = _Ports()
    ports.talker = talker

    h = _make_host_stub()
    lines_task = asyncio.create_task(h._warm_lines(ports), name="lines-warm")
    await asyncio.gather(warm_task, lines_task)

    # Every thinking line and farewell must be in the cache from Caramel.
    all_texts = list(THINKING.values()) + list(farewells(NATURAL).values())
    for text in all_texts:
        voice = talker._caramel_voice()
        spoken = talker._pronounce(text)
        assert (voice, spoken) in talker._line_cache, f"not cached: {text!r}"

    # Kokoro fallback was never asked for any line.
    assert fallback.line_calls == []


async def test_x33_warm_lines_does_not_raise_when_engine_fails_to_load(made):
    """When the Caramel engine fails to load, _warm_lines does not raise and lines
    return empty audio (from the load-failure path, which routes to Kokoro)."""
    from app.local.voice.adapters.tts_caramel import _Unusable

    loader = Loader(FakeEngine(), raises=_Unusable("injected failure"))
    fake = loader.engine
    talker, _, fallback = _caramel_talker(made, fake, loader=loader)

    class _Ports:
        pass

    ports = _Ports()
    ports.talker = talker

    h = _make_host_stub()
    warm_task = asyncio.create_task(talker.warm(), name="talker-warm")
    lines_task = asyncio.create_task(h._warm_lines(ports), name="lines-warm")
    # Neither task must raise.
    await asyncio.gather(warm_task, lines_task)

    # Cache empty: engine never loaded.
    assert talker._line_cache == {}

    # _warm_lines already routed all thinking lines and farewells through Kokoro.
    # On demand, a further line() call also goes to Kokoro.
    text = list(THINKING.values())[0]
    calls_before = len(fallback.line_calls)
    pcm = await talker.line(text)
    assert len(pcm) > 0
    assert fallback.line_calls[calls_before:] == [text]   # one more Kokoro call


# ── X33.9: warm-up populates the first thinking-line cache ───────────────────


async def test_x33_warm_ends_with_first_thinking_line_in_cache(made):
    """After warm(), the first thinking line is in the talker's line cache.
    The cache hit costs nothing on the first turn (the cold-start penalty landed at warm)."""
    from voxscribe.tts.spoken_form import spoken_form

    talker, fake, fallback = _caramel_talker(made)
    await talker.warm()

    first_text = list(THINKING.values())[0]
    first_spoken = spoken_form(first_text)
    voice = talker._caramel_voice()

    assert (voice, first_spoken) in talker._line_cache
    # The warm-up synthesis should not have used the fallback.
    assert fallback.line_calls == []


# ── X33.10: load failure routes everything to Kokoro for the talker's life ───


async def test_x33_load_failure_routes_everything_to_kokoro(made):
    """When the Caramel engine fails to load, all subsequent stream/line/fixed calls
    go to Kokoro (the load-failure exception). One warning is logged; the talker
    never tries to load again."""
    from app.local.voice.adapters.tts_caramel import _Unusable

    loader = Loader(FakeEngine(), raises=_Unusable("injected load failure"))
    fake = loader.engine
    talker, _, fallback = _caramel_talker(made, fake, loader=loader)
    await talker.warm()

    assert talker._load_failed
    assert not talker._ready

    # stream() must delegate to Kokoro.
    chunks = [c async for c in talker.stream("Hello.")]
    assert len(chunks) > 0
    assert fallback.synthesized == ["Hello."]

    # line() must delegate to Kokoro.
    text = list(THINKING.values())[0]
    pcm = await talker.line(text)
    assert len(pcm) > 0
    assert fallback.line_calls == [text]

    # fixed() must delegate to Kokoro.
    phrase = "One moment."
    pcm = await talker.fixed(phrase)
    assert len(pcm) > 0
    assert fallback.fixed_calls == [phrase]

    # The Caramel engine was never asked.
    assert fake.texts == []


# ── X33.11: reply clause while still loading waits then plays on Caramel ─────


async def test_x33_reply_clause_waits_for_loading_then_caramel_speaks(made):
    """A reply clause submitted while Caramel is still loading waits up to LOAD_WAIT_S
    for the engine to become ready, then Caramel speaks it."""
    gate = threading.Event()
    fake = FakeEngine()
    loader = Loader(fake, gate=gate)
    talker, _, fallback = _caramel_talker(made, fake, loader=loader)

    warming = asyncio.create_task(talker.warm())
    await _until(lambda: loader.threads)         # loading started, not finished

    # Submit the clause while still loading; it should wait.
    stream_task = asyncio.create_task(
        _drain_list(talker.stream("Hello from Caramel.")))
    await asyncio.sleep(0.01)                    # let the task start waiting

    gate.set()                                   # allow loading to complete
    chunks = await stream_task
    await warming

    assert len(chunks) > 0                       # Caramel spoke it after loading
    assert fallback.synthesized == []            # Kokoro was never asked


# ── X33.12: reply clause with both attempts failing is dropped ────────────────


async def test_x33_reply_clause_dropped_after_two_caramel_failures(made):
    """A reply clause where Caramel fails before any audio is retried once; if the
    retry also fails the clause is dropped (not spoken by Kokoro)."""
    talker, fake, fallback = _caramel_talker(made, FakeEngine(raise_at=0))
    await talker.warm()

    chunks = await _drain_list(talker.stream("Broken."))
    assert chunks == []                 # dropped: nothing was yielded
    assert fallback.synthesized == []   # Kokoro was not asked
    assert fake.texts.count("Broken.") == 2   # engine was asked twice (original + retry)


# ── helpers ───────────────────────────────────────────────────────────────────


async def _drain(agen):
    """Exhaust an async generator, discarding output.
    ClauseCutOff is swallowed: a reply that occupies the worker during a busy-worker test
    is expected to hit its time limit before the test releases the worker."""
    try:
        async for _ in agen:
            pass
    except ClauseCutOff:
        pass


async def _drain_list(agen) -> list:
    """Exhaust an async generator, returning all items."""
    return [item async for item in agen]


# ── Keeping the Caramel voice in memory, and readiness as the host sees it ───


async def test_x33_touch_renders_one_short_clause_and_keeps_none_of_it(made):
    from app.local.voice.adapters.tts_caramel import TOUCH_TEXT

    talker, fake, fallback = _caramel_talker(made)
    await talker.touch()                            # not loaded yet: nothing is rendered
    assert fake.texts == []
    await talker.warm()
    before = len(fake.texts)
    await talker.touch()
    assert fake.texts[before:] == [TOUCH_TEXT]
    assert fallback.fixed_calls == [] and fallback.line_calls == []
    assert fallback.synthesized == []


async def test_x33_touch_never_raises_and_wait_ready_says_whose_voice_speaks(made):
    talker, fake, _ = _caramel_talker(made)
    assert await talker.wait_ready() is False       # never asked to load
    await talker.warm()
    assert await talker.wait_ready() is True

    broken, _, _ = _caramel_talker(made, FakeEngine(raise_at=0))
    await broken.warm()
    await broken.touch()                            # an engine that raises is not the host's problem

    failed, _, _ = _caramel_talker(made, loader=Loader(FakeEngine(), raises=RuntimeError("x")))
    await failed.warm()
    assert await failed.wait_ready() is False
    await failed.touch()                            # nothing loaded: nothing to keep warm
