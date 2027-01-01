"""Recognizer over faster-whisper.

`transcribe` is the wake confirm pass (WhisperConfirm, a small model with word timings, separate
from the session recognizer so a candidate never queues behind a live turn). `open_stream` is a
voxscribe-core LiveTranscriber over the configured ASR provider, one per turn.
"""
from __future__ import annotations

import logging

import numpy as np
from voxscribe.session.ports import TranscriptionResult, TranscriptSegment

from app.local.voice.adapters.wake_confirm import WhisperConfirm

log = logging.getLogger("asr")

MIC_SOURCE_TAG = 0
TOUCH_SAMPLES = 16000           # one second, for the decode that keeps a model in memory
INT16_SCALE = 32767
PARTIAL_UPDATE_INTERVAL_MS = 500
DEFAULT_MAX_SEGMENT_MS = 15_000
EARLY_MS = 128                  # quiet this long after a word: what was said is written down now, and not when the pause has been judged


class WhisperRecognizer:
    def __init__(self, asr_provider=None, settings=None, confirm: WhisperConfirm | None = None):
        self._asr = asr_provider
        self._settings = settings
        self._confirm = confirm or WhisperConfirm()

    def warm(self) -> None:
        """Load both models and run each once, before the first wake. They are two models: the
        small one that checks the wake phrase and the one that hears a session's words. Loading
        only the first left the second to load after the wake word, during the first words."""
        self._confirm.warm()
        self.touch()

    def touch(self) -> None:
        """One short decode on each model, so neither has been pushed out of memory when it is
        next needed. Never raises: a decode that fails here fails again, loudly, in a turn."""
        try:
            self._confirm(np.zeros(TOUCH_SAMPLES, dtype=np.float32))
            touch = getattr(self._asr, "touch", None)
            if touch is not None:
                touch()
        except Exception as exc:  # noqa: BLE001
            log.warning("asr: the recognizer could not be kept warm: %s", type(exc).__name__)

    @property
    def sure(self) -> float | None:
        """How sure it was of the last stretch of words of a turn, from 0 to 1."""
        return getattr(self._asr, "sure", None)

    def transcribe(self, pcm_float32_mono: np.ndarray) -> TranscriptionResult:
        words = tuple(self._confirm(pcm_float32_mono))
        return TranscriptionResult(text=" ".join(w.word.strip() for w in words), words=words)

    def confirm_words(self, pcm_float32_mono: np.ndarray, prompt: str | None = None):
        """The short confirm pass, primed with the phrase being listened for (the wake detector's
        recognizer pass; one model, already loaded)."""
        return self._confirm(pcm_float32_mono, prompt=prompt)

    def open_stream(self, session_id: str) -> _LiveStream | None:
        if self._asr is None:
            return None
        from voxscribe.meeting.live import LiveTranscriber

        s = self._settings
        early = _Once(self._asr) if getattr(s, "quick_words", False) else None
        return _LiveStream(LiveTranscriber(
            early or self._asr,
            session_id=session_id,
            vad_mode=getattr(s, "live_vad_mode", "adaptive"),
            max_segment_ms=getattr(s, "live_max_segment_ms", DEFAULT_MAX_SEGMENT_MS) or None,
            partial_update_interval_ms=PARTIAL_UPDATE_INTERVAL_MS,
        ), asr=self._asr, early=early)


class _Once:
    """An ASR provider that decodes the words before a pause once (VOX-RPL-001). The stream writes them down as soon as the person is quiet;
    the final decode at the end of the turn is given the same words with more quiet after them, and gets the same answer without a decode."""

    def __init__(self, asr) -> None:
        self._asr = asr
        self.stream = None              # the LiveTranscriber that asks
        self.no_speech_prob: float | None = None
        self.reused = False
        self._pause: tuple[int, int] | None = None      # (where the utterance began, where its quiet began)
        self._found = None

    def _here(self) -> tuple[int, int] | None:
        t = self.stream
        return None if t is None or t.silence_start_ms is None else (t.buffer_start_ms, t.silence_start_ms)

    def due(self) -> bool:
        """Whether the person has just stopped, and these words were not written down yet."""
        t, here = self.stream, self._here()
        return here is not None and t.in_speech and here != self._pause and t.elapsed_ms - t.silence_start_ms >= EARLY_MS

    def write_down(self) -> None:
        self._pause, self._found = self._here(), None
        measure = getattr(self._asr, "measure_no_speech", None)
        if measure is None:
            self.stream._update_partials("mic")         # the decode of a partial, now and not at the next half second of speech
        else:
            _, self.no_speech_prob = measure(lambda: self.stream._update_partials("mic"))

    def transcribe(self, samples, sample_rate, session_id, initial_prompt=None):
        if self._found is not None and self._pause == self._here():
            self.reused = True
            return self._found
        found = self._asr.transcribe(samples, sample_rate, session_id, initial_prompt)
        self._found = found if self._pause is not None and self._pause == self._here() else None
        return found


class _LiveStream:
    """One turn's recognizer stream. After flush(), no_speech_prob is Whisper's probability that
    the final decode was not speech, or None when the ASR provider does not report it."""

    def __init__(self, transcriber, asr=None, early: _Once | None = None) -> None:
        self._tr = transcriber
        self._early = early
        if early is not None:
            early.stream = transcriber
        self._measure = getattr(asr, "measure_no_speech", None)
        self.no_speech_prob: float | None = None

    def push(self, pcm_float32_mono: np.ndarray) -> list[TranscriptSegment]:
        pcm16 = (np.asarray(pcm_float32_mono) * INT16_SCALE).clip(-INT16_SCALE - 1, INT16_SCALE)
        found = _segments(self._tr.push_audio(MIC_SOURCE_TAG, pcm16.astype("<i2").tobytes()))
        if self._early is not None and self._early.due():
            self._early.write_down()
        return found

    def pop_partials(self) -> list[TranscriptSegment]:
        return _segments(self._tr.pop_partials())

    @property
    def heard_ms(self) -> int:
        """How much sound it was given."""
        return self._tr.elapsed_ms

    @property
    def speaking(self) -> bool:
        """Whether the last sound had speech in it: the pause after a word does not."""
        return self._tr.in_speech and self._tr.silence_start_ms is None

    def flush(self) -> list[TranscriptSegment]:
        if self._measure is None:
            self.no_speech_prob = None
            return _segments(self._tr.flush())
        if self._early is not None:
            self._early.reused = False
        segs, self.no_speech_prob = self._measure(self._tr.flush)
        if self._early is not None and self._early.reused:
            self.no_speech_prob = self._early.no_speech_prob
        return _segments(segs)


def _segments(segs) -> list[TranscriptSegment]:
    return [TranscriptSegment(id=s.id, text=s.text, start_ms=s.start_ms, end_ms=s.end_ms,
                              state=s.state, source=s.source, speaker=s.speaker) for s in segs]
