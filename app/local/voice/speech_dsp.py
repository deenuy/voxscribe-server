"""Signal steps between a voice provider and playback: rate conversion and loudness levelling.

Both work on a clause as it streams, a chunk at a time, and keep their state for the length of
one clause. Numpy only; nothing here knows a provider.

Why they exist (measured on Caramel-2's streaming path, 24 reference clauses): its native rate is
48 kHz and playback runs at 24 kHz, and its level differs by about 10 dB from clause to clause
and falls inside a long one.
"""
from __future__ import annotations

import numpy as np

_FRAME_S = 0.02                 # loudness is measured on 20 ms frames
_ABS_GATE = 10 ** (-60 / 10)    # frame power below this is silence (-60 dBFS)
_REL_GATE = 10 ** (-10 / 10)    # frames this far under the mean of the rest are pauses (-10 dB)
_MIN_SPEECH_FRAMES = 3          # fewer speech frames than this (60 ms) is not a level


def _frame_power(pcm: np.ndarray, rate: int) -> np.ndarray:
    n = max(1, int(rate * _FRAME_S))
    count = len(pcm) // n
    if not count:
        return np.zeros(0, dtype=np.float64)
    frames = pcm[: count * n].astype(np.float64).reshape(count, n)
    return np.mean(frames * frames, axis=1)


def clause_loudness_db(pcm: np.ndarray, rate: int) -> float:
    """How loud the speech in `pcm` is, in dBFS, with its pauses left out.

    The mean power of the 20 ms frames that carry speech: frames under -60 dBFS are dropped, then
    frames more than 10 dB under the mean of what is left (the two gates loudness meters use).
    A plain mean would call a clause quiet because it has a pause in it.
    """
    power = _frame_power(np.asarray(pcm, dtype=np.float32).reshape(-1), rate)
    power = power[power > _ABS_GATE]
    if not len(power):
        return -120.0
    power = power[power > np.mean(power) * _REL_GATE]
    return float(10 * np.log10(np.mean(power)))


class Decimator:
    """Convert a stream from `in_rate` down to `out_rate` (a whole-number ratio), a chunk at a
    time, through a low-pass filter so nothing above the new half rate folds back as noise.

    The output of the chunks, joined, is the same as converting the whole clause at once.
    """

    def __init__(self, in_rate: int, out_rate: int, taps: int = 95) -> None:
        if in_rate % out_rate:
            raise ValueError(f"cannot convert {in_rate} Hz to {out_rate} Hz: not a whole ratio")
        self.factor = in_rate // out_rate
        self.out_rate = out_rate
        if self.factor == 1:
            self._kernel = None
            return
        # Windowed sinc, cut a little under the new half rate; a Kaiser window at this length
        # leaves the band above it more than 70 dB down.
        cutoff = 0.47 / self.factor                       # in cycles per input sample
        n = np.arange(taps) - (taps - 1) / 2
        kernel = 2 * cutoff * np.sinc(2 * cutoff * n) * np.kaiser(taps, 8.6)
        self._kernel = (kernel / kernel.sum()).astype(np.float32)
        # The filter's delay is primed away, so the first output sample lines up with the first
        # input sample and a clause loses nothing at its start.
        self._history = np.zeros(taps - 1, dtype=np.float32)
        self._skip = (taps - 1) // 2
        self._phase = 0

    def process(self, chunk: np.ndarray) -> np.ndarray:
        chunk = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if self._kernel is None or not len(chunk):
            return chunk
        joined = np.concatenate([self._history, chunk])
        self._history = joined[-(len(self._kernel) - 1):]
        filtered = np.convolve(joined, self._kernel, mode="valid")      # one per input sample
        if self._skip:
            drop = min(self._skip, len(filtered))
            filtered = filtered[drop:]
            self._skip -= drop
        out = filtered[self._phase:: self.factor]
        self._phase = (self._phase - len(filtered)) % self.factor
        return np.ascontiguousarray(out, dtype=np.float32)

    def flush(self) -> np.ndarray:
        """The last few samples still inside the filter, at the end of a clause."""
        if self._kernel is None:
            return np.zeros(0, dtype=np.float32)
        return self.process(np.zeros((len(self._kernel) - 1) // 2, dtype=np.float32))


class ClauseLeveller:
    """Bring a streamed clause to one loudness, a chunk at a time.

    The level is measured on the speech of the last `window_s` seconds, the arriving chunk
    included: a chunk is whole when it arrives, so it is played at a gain that already knows it.
    Pauses and breaths are left out of the measurement, and a stretch with no speech in it keeps
    the gain it had, so silence is not turned up. The gain falls at once and rises at no more than
    `rise_db_per_s`, so the quiet start of a word after a pause is not thrown forward. Each change
    of gain is spread over `ramp_s`, so there is no step to hear, and a soft ceiling keeps a
    raised peak from clipping.

    The defaults were set on the 24 reference clauses through Caramel-2's streaming path, where
    they bring clause loudness from a spread of about 10 dB to about 2 dB.
    """

    def __init__(self, rate: int, *, target_db: float = -22.0, max_gain_db: float = 24.0,
                 min_gain_db: float = -12.0, window_s: float = 0.64, floor_db: float = -40.0,
                 rise_db_per_s: float = 12.0, ramp_s: float = 0.05,
                 ceiling: float = 0.9) -> None:
        self._rate = rate
        self._target_db = target_db
        self._max_gain_db = max_gain_db
        self._min_gain_db = min_gain_db
        self._floor_db = floor_db              # a window quieter than this holds no speech
        self._rise_db_per_s = rise_db_per_s
        self._ramp = max(1, int(ramp_s * rate))
        self._ceiling = ceiling
        self._keep = max(1, int(round(window_s / _FRAME_S)))
        self._frames = np.zeros(0, dtype=np.float64)    # frame power of the last window
        self._gain_db: float | None = None              # gain at the end of the last chunk
        self._unlevelled = False                         # audio went out before any gain was set

    def _window_level_db(self) -> float | None:
        """Speech level of the window in dBFS, or None when it holds too little speech."""
        power = self._frames[self._frames > _ABS_GATE]
        if not len(power):
            return None
        speech = power[power > np.mean(power) * _REL_GATE]
        level = float(10 * np.log10(np.mean(speech)))
        return level if len(speech) >= _MIN_SPEECH_FRAMES and level > self._floor_db else None

    def process(self, chunk: np.ndarray) -> np.ndarray:
        chunk = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if not len(chunk):
            return chunk
        self._frames = np.concatenate([self._frames, _frame_power(chunk, self._rate)])[-self._keep:]
        level = self._window_level_db()
        gain = self._gain_db
        if level is not None:
            gain = float(np.clip(self._target_db - level, self._min_gain_db, self._max_gain_db))
            if self._gain_db is not None:
                gain = min(gain, self._gain_db + self._rise_db_per_s * len(chunk) / self._rate)
        if gain is None:
            self._unlevelled = True
            return chunk                       # nothing but silence so far: played as it came
        # The clause's first chunk takes its gain whole. Audio already played as it came (a
        # quiet lead-in) was at no gain, so the first gain is ramped in from there.
        start = self._gain_db if self._gain_db is not None else (0.0 if self._unlevelled else gain)
        self._gain_db = gain
        ramp = min(len(chunk), self._ramp)
        envelope = np.full(len(chunk), 10 ** (gain / 20), dtype=np.float32)
        envelope[:ramp] = 10 ** (np.linspace(start, gain, ramp, dtype=np.float32) / 20)
        return self._soft_ceiling(chunk * envelope)

    def _soft_ceiling(self, pcm: np.ndarray) -> np.ndarray:
        knee = self._ceiling * 0.8
        over = np.abs(pcm) > knee
        if not over.any():
            return pcm
        room = self._ceiling - knee
        out = pcm.copy()
        excess = np.abs(pcm[over]) - knee
        out[over] = np.sign(pcm[over]) * (knee + room * np.tanh(excess / room))
        return out
