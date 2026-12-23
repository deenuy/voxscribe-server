"""Rate conversion and loudness levelling between a voice provider and playback (speech_dsp).

Part of X30. Synthetic signals only: tones for the filter, speech-like noise bursts for the
leveller, each streamed a chunk at a time the way a provider delivers a clause.
"""
from __future__ import annotations

import numpy as np
import pytest

from app.local.voice.speech_dsp import ClauseLeveller, Decimator, clause_loudness_db

IN_RATE, OUT_RATE = 48_000, 24_000
CHUNK = OUT_RATE * 320 // 1000            # 320 ms at 24 kHz, the provider's chunk length


def _tone(freq: float, seconds: float, rate: int = IN_RATE, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _rms_db(pcm: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(pcm.astype(np.float64) ** 2)))


def _middle(pcm: np.ndarray, edge: int = 500) -> np.ndarray:
    return pcm[edge:-edge]


def _bursts(level_db: float, seconds: float = 2.4, rate: int = OUT_RATE, seed: int = 1) -> np.ndarray:
    """Speech-like: noise in 200 ms syllables with 100 ms pauses, at `level_db` while sounding."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    noise = rng.standard_normal(n)
    on, period = int(0.2 * rate), int(0.3 * rate)
    envelope = np.zeros(n)
    window = np.hanning(on)
    for start in range(0, n - on, period):
        envelope[start:start + on] = window
    pcm = noise * envelope
    sounding = pcm[envelope > 0.5]
    pcm *= 10 ** (level_db / 20) / np.sqrt(np.mean(sounding ** 2))
    return pcm.astype(np.float32)


def _chunks(pcm: np.ndarray, size: int = CHUNK):
    return [pcm[i:i + size] for i in range(0, len(pcm), size)]


def _level(pcm: np.ndarray, leveller: ClauseLeveller | None = None) -> list[np.ndarray]:
    leveller = leveller or ClauseLeveller(OUT_RATE)
    return [leveller.process(c) for c in _chunks(pcm)]


# ── Decimator ────────────────────────────────────────────────────────────────


def test_a_1khz_tone_keeps_its_level_through_the_decimator():
    tone = _tone(1000, 1.0)
    d = Decimator(IN_RATE, OUT_RATE)
    out = np.concatenate([d.process(tone), d.flush()])
    assert abs(_rms_db(_middle(out)) - _rms_db(_middle(tone))) < 0.1


def test_a_15khz_tone_is_more_than_60_db_down():
    tone = _tone(15_000, 1.0)
    d = Decimator(IN_RATE, OUT_RATE)
    out = np.concatenate([d.process(tone), d.flush()])
    assert _rms_db(_middle(tone)) - _rms_db(_middle(out)) > 60


def test_chunked_output_equals_whole_output_exactly():
    rng = np.random.default_rng(7)
    pcm = rng.standard_normal(IN_RATE).astype(np.float32) * 0.2
    whole = Decimator(IN_RATE, OUT_RATE)
    expected = np.concatenate([whole.process(pcm), whole.flush()])
    for sizes in ((15_360,), (1, 2, 3, 15_359), (4_097, 61)):
        d, pieces, i, k = Decimator(IN_RATE, OUT_RATE), [], 0, 0
        while i < len(pcm):
            n = sizes[k % len(sizes)]
            pieces.append(d.process(pcm[i:i + n]))
            i, k = i + n, k + 1
        pieces.append(d.flush())
        assert np.array_equal(np.concatenate(pieces), expected), sizes


@pytest.mark.parametrize("n", [15_360, 15_361, 1, 2, 99])
def test_output_is_half_the_input_rounded_up_after_flush(n):
    d = Decimator(IN_RATE, OUT_RATE)
    out = np.concatenate([d.process(np.ones(n, np.float32)), d.flush()])
    assert len(out) == -(-n // 2)


def test_a_rate_that_is_not_a_whole_ratio_is_refused():
    with pytest.raises(ValueError):
        Decimator(44_100, OUT_RATE)


# ── ClauseLeveller ───────────────────────────────────────────────────────────


def test_a_quiet_clause_and_a_loud_clause_land_within_3_db():
    # 24 dB apart, the quiet one above the leveller's speech floor (-40 dBFS).
    quiet, loud = _bursts(-36.0, seed=2), _bursts(-12.0, seed=3)
    assert clause_loudness_db(loud, OUT_RATE) - clause_loudness_db(quiet, OUT_RATE) > 20
    levelled = [clause_loudness_db(np.concatenate(_level(c)), OUT_RATE) for c in (quiet, loud)]
    assert abs(levelled[0] - levelled[1]) < 3.0


def test_silence_is_returned_unchanged_and_does_not_raise_the_gain_of_what_follows():
    leveller = ClauseLeveller(OUT_RATE)
    rng = np.random.default_rng(4)
    hush = (rng.standard_normal(CHUNK) * 10 ** (-75 / 20)).astype(np.float32)
    assert np.array_equal(leveller.process(hush), hush)        # nothing to measure yet

    speech = _bursts(-20.0, seconds=1.28, seed=5)
    before = _level(speech, leveller)
    gain_before = _rms_db(before[-1]) - _rms_db(_chunks(speech)[-1])
    for _ in range(6):                                         # two seconds of silence
        leveller.process(np.zeros(CHUNK, np.float32))
    quiet = _bursts(-34.0, seconds=0.32, seed=6)               # needs 14 dB more gain
    after = leveller.process(quiet)
    gain_after = _rms_db(after[1200:]) - _rms_db(quiet[1200:])  # past the ramp
    rise_limit_db = 12.0 * len(quiet) / OUT_RATE
    assert 1.0 < gain_after - gain_before <= rise_limit_db + 0.1


def test_output_never_exceeds_the_ceiling():
    pcm = _bursts(-40.0, seed=8)
    pcm[::997] = 0.8                                           # peaks the gain would push past 1
    out = np.concatenate(_level(pcm))
    assert np.max(np.abs(out)) <= 0.9


def _growing_tone(start_amp: float) -> np.ndarray:
    n = OUT_RATE * 3
    t = np.arange(n) / OUT_RATE
    return (np.geomspace(start_amp, 0.2, n) * np.sin(2 * np.pi * 190 * t)).astype(np.float32)


def _assert_no_step(pcm: np.ndarray) -> None:
    chunks = _chunks(pcm)
    out_chunks = _level(pcm)
    gains = [_rms_db(o) - _rms_db(c) for o, c in zip(out_chunks, chunks, strict=True)]
    assert max(abs(a - b) for a, b in zip(gains, gains[1:], strict=False)) > 1.0    # the gain does change
    out = np.concatenate(out_chunks)
    for b in range(CHUNK, len(pcm), CHUNK):
        gain_here = abs(out[b - 1] / pcm[b - 1])                       # the gain arriving at b
        assert abs(out[b] - out[b - 1]) <= abs(pcm[b] - pcm[b - 1]) * gain_here * 1.001 + 1e-7, b


def test_a_change_of_gain_is_never_a_step_at_a_chunk_boundary():
    # A tone growing louder from above the speech floor: the gain falls from chunk to chunk.
    _assert_no_step(_growing_tone(0.02))


def test_the_first_gain_after_audio_under_the_floor_is_not_a_step():
    # The first chunks are under the floor and are played as they came; the first measured
    # chunk then has its gain ramped in from none, not applied on its first sample.
    _assert_no_step(_growing_tone(0.005))
