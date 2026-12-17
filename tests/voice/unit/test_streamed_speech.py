"""Streamed speech (CA03): a clause reaches the speaker in chunks and is still one clause.

Three levels, all on fakes:

  the device speaker   PortAudioOut.play_clause on the real AudioEngine with a fake output
                       stream: a chunk is written as soon as it exists, a late chunk is a
                       silence inside one playback, the clause is reported heard after its last
                       sample, and a cancel means no later chunk and no report.
  the host             a reply on the sim clock with a talker that delivers each clause in
                       chunks: what is stored after an interruption is counted in clauses
                       (O12 again), a clause cut between two of its chunks is not heard, and the
                       app is told a clause is being spoken once, not once per chunk.
  the wrappers         the thinking-line marker starts at a clause's first audio, not at the
                       start of its synthesis; the gap warning is timed at first audio; the
                       Kokoro talker is one chunk per clause.
"""
from __future__ import annotations

import asyncio
import logging

import numpy as np
import pytest
from voxscribe.session.clause_audio import whole_clause
from voxscribe.session.ports import AudioOut, SpokenClause, Talker

from app.local import audio_engine as ae
from app.local import tts_engine
from app.local.voice.adapters.audio_portaudio import PortAudioOut
from app.local.voice.adapters.tts_kokoro import KokoroTalker
from app.local.voice.barge_in import (
    BARGE_IN_ENERGY_THRESHOLD,
    BARGE_IN_FRAME_MS,
    BARGE_IN_ONSET_GUARD_MS,
    BargeInDetector,
)
from app.local.voice.host import (
    SAMPLE_RATE,
    StreamClock,
    VoiceConfig,
    VoiceHost,
    _ClauseTalker,
    _FirstAudio,
)

from .fakes import (
    SPEECH_MS_PER_CHAR,
    Burst,
    ChunkedSimTalker,
    FakeAudioOut,
    FakeDelegate,
    FakeTalker,
    sim_ports,
)
from .test_barge_in import engine  # noqa: F401 - the AudioEngine on a fake output stream

RATE = 24_000
LOUD = BARGE_IN_ENERGY_THRESHOLD * 3
INTERJECTION_MS = 1200
SCENARIOS = 10
PIECES = 4
CLAUSES = ["Hello,", "I found", "three results for your search.",
           "The first is a bakery on Main Street.", "The second is a cafe.",
           "The third is closed today."]


def _ms(text: str) -> int:
    return len(text) * SPEECH_MS_PER_CHAR


async def _spin(n: int = 50) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def _slice(eng) -> int:
    return eng.playback_rate * ae.PLAYBACK_SLICE_MS // 1000


def _clause(audio, text: str = "One.") -> SpokenClause:
    return SpokenClause(text=text, audio=audio, sample_rate=RATE)


# ── the device speaker ───────────────────────────────────────────────────────


def test_the_device_speaker_and_the_kokoro_talker_satisfy_the_streamed_ports():
    assert isinstance(PortAudioOut(None), AudioOut)
    assert isinstance(KokoroTalker(), Talker)


async def test_each_chunk_is_written_as_it_arrives_and_the_clause_is_heard_after_the_last(engine):  # noqa: F811
    await engine.start()
    try:
        n, more = _slice(engine), asyncio.Event()
        heard: list[str] = []

        async def audio():
            yield np.zeros(n * 2, np.float32)
            await more.wait()                    # the voice is still making the next chunk
            yield np.zeros(n, np.float32)

        task = asyncio.create_task(PortAudioOut(engine).play_clause(
            _clause(audio()), on_played=lambda: heard.append("One.")))
        await _spin()
        # The first chunk is at the device while the second does not exist yet.
        assert engine._playback_stream.writes == [n, n] and heard == []
        more.set()
        await task
        await _spin()
        assert engine._playback_stream.writes == [n, n, n]
        assert heard == ["One."] and not engine.is_playing
    finally:
        await engine.stop()


async def test_a_late_chunk_is_a_silence_inside_one_playback(engine):  # noqa: F811
    """X29: a talker that stalls for longer than the queue holds. The engine keeps counting as
    playing, so the interruption detector sees one playback start, with one onset guard."""
    await engine.start()
    try:
        n, more = _slice(engine), asyncio.Event()
        frame = np.zeros(SAMPLE_RATE * BARGE_IN_FRAME_MS // 1000, np.float32)
        detector, starts = BargeInDetector(SAMPLE_RATE), 0

        def capture_frame() -> None:
            nonlocal starts
            was = detector._was_playing
            detector.feed(frame, playing=engine.is_playing)
            starts += detector._was_playing and not was

        async def audio():
            yield np.zeros(n, np.float32)
            await more.wait()
            yield np.zeros(n, np.float32)

        task = asyncio.create_task(PortAudioOut(engine).play_clause(_clause(audio())))
        await _spin()
        assert engine._playback_q.empty() and not engine._writing      # the queue ran dry
        for _ in range(2 * BARGE_IN_ONSET_GUARD_MS // BARGE_IN_FRAME_MS):
            capture_frame()                                            # a long stall
        assert engine.is_playing and starts == 1
        more.set()
        await task
        await _spin()
        capture_frame()
        assert starts == 1 and not engine.is_playing                   # one playback, now over
    finally:
        await engine.stop()


async def test_without_a_clause_the_same_gap_is_two_playbacks(engine):  # noqa: F811
    """The control for the test above: two arrays queued apart are two playbacks."""
    await engine.start()
    try:
        await engine.play(np.zeros(_slice(engine), np.float32), block=True)
        await _spin()
        assert not engine.is_playing
    finally:
        await engine.stop()


async def test_a_cancel_mid_clause_plays_no_later_chunk_and_the_clause_is_not_heard(engine):  # noqa: F811
    await engine.start()
    try:
        n, more = _slice(engine), asyncio.Event()
        heard: list[str] = []
        made: list[int] = []

        async def audio():
            for i in range(3):
                made.append(i)
                yield np.zeros(n, np.float32)
                await more.wait()

        out = PortAudioOut(engine)
        task = asyncio.create_task(out.play_clause(
            _clause(audio()), on_played=lambda: heard.append("One.")))
        await _spin()
        assert engine.is_playing
        out.stop_playback()
        assert not engine.is_playing                 # the hold ends with the cancel, at once
        more.set()
        await task
        await _spin()
        assert engine._playback_stream.writes == [n] and heard == []
        assert made == [0, 1]                        # the chunk made after the cancel is dropped
    finally:
        await engine.stop()


async def test_a_clause_with_no_audio_writes_nothing_and_is_not_heard(engine):  # noqa: F811
    await engine.start()
    try:
        heard: list[str] = []

        async def nothing(text: str):
            return None

        await PortAudioOut(engine).play_clause(_clause(whole_clause(nothing, "One.")),
                                               on_played=lambda: heard.append("One."))
        await _spin()
        assert engine._playback_stream.writes == [] and heard == [] and not engine.is_playing
    finally:
        await engine.stop()


async def test_a_talker_that_fails_mid_clause_releases_the_playback(engine):  # noqa: F811
    await engine.start()
    try:
        heard: list[str] = []

        async def audio():
            yield np.zeros(_slice(engine), np.float32)
            raise RuntimeError("synthesis fault injected")

        with pytest.raises(RuntimeError):
            await PortAudioOut(engine).play_clause(_clause(audio()),
                                                   on_played=lambda: heard.append("One."))
        await _spin()
        assert heard == [] and not engine.is_playing
    finally:
        await engine.stop()


async def test_a_clause_at_another_sample_rate_is_refused_before_any_audio(engine):  # noqa: F811
    await engine.start()
    try:
        pulled: list[int] = []

        async def audio():
            pulled.append(1)
            yield np.zeros(8, np.float32)

        with pytest.raises(ValueError):
            await PortAudioOut(engine).play_clause(
                SpokenClause(text="One.", audio=audio(), sample_rate=48_000))
        assert pulled == []
    finally:
        await engine.stop()


# ── the host: the record is kept in clauses ──────────────────────────────────


async def _reply(ports, capture, *, publish=None):
    host = VoiceHost(VoiceConfig(), ports=ports, publish=publish)
    return await asyncio.wait_for(
        host._reply("s1", 1, "find me a bakery", audio_q=capture, turn_end_ms=0), 10)


def _fully_played(clauses, silent_at_ms: float) -> list[str]:
    out, t = [], 0.0
    for c in clauses:
        t += _ms(c)
        if t <= silent_at_ms:
            out.append(c)
    return out


@pytest.mark.parametrize("case", range(SCENARIOS))
async def test_stored_turn_equals_played_audio_within_one_clause_when_clauses_stream(case):
    """O12 with a streaming voice: interrupted at ten points through a six-clause reply."""
    total = sum(_ms(c) for c in CLAUSES)
    at = total * (case + 0.5) / (SCENARIOS + 1)
    burst = Burst(at_playback_ms=at, dur_ms=INTERJECTION_MS, amp=LOUD)
    ports, capture = sim_ports([burst], delegate=FakeDelegate([CLAUSES]),
                               talker=ChunkedSimTalker(PIECES))
    result = await _reply(ports, capture)

    played = _fully_played(CLAUSES, ports.audio_out.stops[0][2])
    assert ports.store.turns[0][1].sentences == played, case
    assert result.text == " ".join(played)


async def test_a_clause_cut_between_two_of_its_chunks_is_released_and_not_heard():
    clauses = CLAUSES[:3]
    # Half way through the third clause: two of its four chunks have played to their end.
    at = _ms(clauses[0]) + _ms(clauses[1]) + _ms(clauses[2]) / 2
    burst = Burst(at_playback_ms=at, dur_ms=INTERJECTION_MS, amp=LOUD)
    ports, capture = sim_ports([burst], delegate=FakeDelegate([clauses]),
                               talker=ChunkedSimTalker(PIECES))
    result = await _reply(ports, capture)

    assert result.text == "Hello, I found"
    heard = ports.store.interruptions[1]
    assert heard.played_text == "Hello, I found" and heard.full_text == " ".join(clauses)


async def test_the_app_is_told_once_per_clause_not_once_per_chunk():
    events: list[dict] = []
    ports, capture = sim_ports([], delegate=FakeDelegate([CLAUSES[:3]]),
                               talker=ChunkedSimTalker(PIECES))
    result = await _reply(ports, capture, publish=lambda kind, data: events.append(dict(data)))

    speaking = [d["text"] for d in events if d.get("phase") == "speaking"]
    assert speaking == ["Hello,", "Hello, I found", " ".join(CLAUSES[:3])]
    assert result.text == " ".join(CLAUSES[:3]) and result.interruption is None
    assert ports.store.turns[0][1].sentences == CLAUSES[:3]


# ── the wrappers ─────────────────────────────────────────────────────────────


class _Recorder(FakeAudioOut):
    def __init__(self) -> None:
        super().__init__()
        self.clause_chunks: list[int] = []

    async def play_clause(self, clause, *, on_played=None) -> None:
        async for chunk in clause.audio:
            self.clause_chunks.append(len(chunk))
        if on_played is not None:
            on_played()


async def test_a_clause_has_started_when_its_first_audio_exists_not_when_synthesis_begins():
    inner, more = _Recorder(), asyncio.Event()
    first = _FirstAudio(inner)

    async def audio():
        await more.wait()                          # synthesis: a thinking line may still be due
        yield np.zeros(4, np.float32)
        yield np.zeros(6, np.float32)

    task = asyncio.create_task(first.play_clause(_clause(audio())))
    await _spin()
    assert not first.started.is_set() and not first.lock.locked()
    more.set()
    await task
    assert first.started.is_set() and inner.clause_chunks == [4, 6]    # nothing lost or reordered


async def test_a_clause_with_no_audio_starts_nothing():
    inner = _Recorder()
    first = _FirstAudio(inner)

    async def nothing(text: str):
        return None

    await first.play_clause(_clause(whole_clause(nothing, "One.")))
    assert not first.started.is_set() and inner.clause_chunks == []


async def test_the_gap_warning_is_timed_at_a_clauses_first_audio(caplog):
    now = [0]

    class Slow(FakeTalker):
        """Each clause: 100 ms of audio whose first chunk takes `first_ms` to make."""

        def __init__(self, first_ms: list[int]) -> None:
            super().__init__()
            self.first_ms = first_ms

        async def stream(self, text: str):
            now[0] += self.first_ms.pop(0)
            yield np.zeros(RATE // 20, np.float32)
            yield np.zeros(RATE // 20, np.float32)

    async def speak(first_ms: list[int]) -> list[str]:
        now[0] = 0
        caplog.clear()
        talker = _ClauseTalker(Slow(first_ms), StreamClock(mono=lambda: now[0]))
        for text in ("One.", "Two."):
            async for _ in talker.stream(text):
                pass
        return [r.getMessage() for r in caplog.records if "gap before clause" in r.getMessage()]

    with caplog.at_level(logging.WARNING, logger="app.local.tts"):
        assert await speak([50, 60]) == []                 # ready inside the first clause's 100 ms
        (warning,) = await speak([50, 250])                # 150 ms after it ended
        assert "clause 2 dur_ms=150" in warning


async def test_the_kokoro_talker_is_one_chunk_per_clause(monkeypatch):
    made = {"Hello.": np.ones(8, np.float32)}

    async def synthesize(text, **kw):
        return made.get(text)

    monkeypatch.setattr(tts_engine, "synthesize", synthesize)
    talker = KokoroTalker()
    assert [len(c) async for c in talker.stream("Hello.")] == [8]
    assert [len(c) async for c in talker.stream("Nothing comes back.")] == []
