"""An audio model's opinion on whether the person is finished (VOX-TRN-003). A hint to the rules, never a decision.

The rules judge a pause by its length and by the words. "Can you tell me" and a voice that stays up may be a question that
is not finished, and "what's the weather tomorrow" is finished long before 0.9 s of silence have passed. How it was said
tells the two apart. Smart Turn v3.2 (Daily, BSD 2-clause, 8.7 MB) listens to the last eight seconds and gives one number,
0 to 1. It runs on this machine and keeps nothing.

HintedSpeech stands in front of the turn detector and asks once in each pause:

    the hint says            and the rules          then
    finished                 words read complete    the turn ends at QUICK_MS instead of the product's pause
    not finished             would end it now       it is held open up to HOLD_MS longer
    unsure, late or failed   anything               the rules, as without it

`watch` asks and counts what it would have done and whether that would have been right, and changes nothing. It is how the bars of VOX-TRN-003 item 4 are
measured before it is turned on. No sound and no word is logged.

The file is not in the repository and is not downloaded by this program. Its checksum and the revision it comes from are, and
no other file is used. The way the sound is made ready for it follows the authors' own example (NOTICE).
"""
from __future__ import annotations

import hashlib
import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from voxscribe.session.ports import TurnDecision
from voxscribe.silence_policy import assess_completeness

from app.local.voice.unfinished import as_judged

log = logging.getLogger("app.local.voice.turn_hint")

OFF, WATCH, ON = "off", "watch", "on"
FILE = "smart-turn-v3.2-cpu.onnx"
SOURCE = "https://huggingface.co/pipecat-ai/smart-turn-v3"
REVISION = "f766f81d3cfdf7737ac64aad813d91bbfd56bf93"     # the commit there whose file has this checksum
SHA256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"

RATE = 16_000
WINDOW = 8 * RATE
MELS, FRAMES = 80, 800
FINISHED, NOT_FINISHED = 0.8, 0.2       # between them it is unsure, and the rules decide
ASK_MS = 300                            # silence before it is asked: the tracker's own hangover
QUICK_MS = 480                          # the shortest pause that ends a turn
HOLD_MS = 1600                          # what an unfinished sentence gets more by its words, too (end_of_turn.py)


class HintUnavailable(RuntimeError):
    pass


def model_file(configured: str = "") -> Path:
    return Path(configured).expanduser() if configured else Path.home() / ".voxscribe" / "turn" / FILE


class SmartTurn:
    """The model. Raises HintUnavailable when the file is missing or is not the one that was checked."""

    def __init__(self, path: Path) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            raise HintUnavailable("no_file") from None
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise HintUnavailable("another_file")
        try:
            import onnxruntime as ort
            from faster_whisper.feature_extractor import FeatureExtractor
        except ImportError:
            raise HintUnavailable("not_installed") from None
        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 2
        self._session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
        self._features = FeatureExtractor(feature_size=MELS, sampling_rate=RATE, chunk_length=8)

    def __call__(self, pcm_float32_mono: np.ndarray) -> float:
        """How sure it is that the person is finished, 0 to 1."""
        x = np.zeros(WINDOW, dtype=np.float32)
        tail = np.asarray(pcm_float32_mono, dtype=np.float32)[-WINDOW:]
        x[WINDOW - len(tail):] = tail                       # the sound stands at the end, silence before it
        x = (x - x.mean()) / np.sqrt(x.var() + 1e-7)
        mel = self._features(x, padding=0)[:, :FRAMES].astype(np.float32)
        return float(np.asarray(self._session.run(None, {"input_features": mel[None]})[0]).reshape(-1)[0])


def load(mode: str, configured: str = ""):
    """The model, or None: turned off, or it cannot be used here, which the log says once."""
    if mode == OFF:
        return None
    try:
        hint = SmartTurn(model_file(configured))
        hint(np.zeros(RATE, dtype=np.float32))              # the first run is the slow one
        return hint
    except Exception as exc:  # noqa: BLE001 - the rules do without it
        log.warning("turn hint: not used reason=%s", exc if isinstance(exc, HintUnavailable) else type(exc).__name__)
        return None


@dataclass
class Counted:
    """What the hint would have done, against what the person then did. Counts, for the trace of the turn."""

    pauses: int = 0         # the hint had an answer
    went_on: int = 0        # and the person went on speaking in the same turn
    early: int = 0          # it would have ended the turn before the rules did
    wrong: int = 0          # and the person went on: it would have cut them off
    held: int = 0           # the rules ended the turn, and it would have waited
    saved_ms: int = 0       # by how much it would have ended the turn earlier, where it was not wrong


class HintedSpeech:
    """A Speech port (voice/adapters/speech_heuristic.py) with the hint in front of it."""

    def __init__(self, inner, hint, mode: str = WATCH) -> None:
        self._inner, self._hint, self._mode = inner, hint, mode
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="turn-hint")
        self._sound: list[np.ndarray] = []
        self._text = ""
        self._counted = Counted()
        self._forget()

    def counted(self) -> Counted | None:
        """What it came to since this was last asked. None: it had nothing to say."""
        counted, self._counted = self._counted, Counted()
        return counted if counted.pauses else None

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def _forget(self) -> None:
        self._answer: Future | None = None
        self._held: tuple[TurnDecision, int] | None = None      # a turn's end that waits, and since when
        self._said = False                                      # what it came to in this pause is in the log
        self._known = False                                     # its answer is counted
        self._early_at: int | None = None                       # the silence at which it would have ended the turn

    def reset(self) -> None:
        self._inner.reset()
        self._sound, self._text = [], ""
        self._forget()

    def update_text(self, text: str) -> None:
        self._text = as_judged(text)
        self._inner.update_text(text)

    def process(self, pcm_float32_mono: np.ndarray) -> list[TurnDecision]:
        self._sound.append(np.array(pcm_float32_mono, dtype=np.float32))
        while len(self._sound) * len(self._sound[0]) > WINDOW + len(self._sound[0]):
            self._sound.pop(0)
        return self._judge(self._inner.process(pcm_float32_mono))

    def tick(self, stream_ms: int) -> list[TurnDecision]:
        return self._judge(self._inner.tick(stream_ms))

    # ------------------------------------------------------------------ internals

    def _judge(self, decisions: list[TurnDecision]) -> list[TurnDecision]:
        closing = next((d for d in decisions if d.closes_turn), None)
        silence = closing.silence_ms if closing is not None else self._inner.silence_ms()     # a turn that is over has none
        if silence == 0 and self._held is None:
            if self._answer is not None:
                self._counted.went_on += self._known            # they went on speaking
                self._counted.wrong += self._early_at is not None
                self._forget()
            return decisions
        if self._held is not None:
            return self._held_until(decisions)
        if self._answer is None and silence >= ASK_MS:
            sound, began = np.concatenate(self._sound), time.monotonic()
            self._answer = self._pool.submit(self._ask, sound, began)
        sure = self._sure()
        if sure is None:
            return decisions
        self._counted.pauses += not self._known
        self._known = True
        if closing is not None and self._early_at is not None:
            self._counted.saved_ms += max(0, closing.silence_ms - self._early_at)
        if closing is not None and sure <= NOT_FINISHED:
            self._tell("hold", sure, closing.silence_ms)
            self._counted.held += 1
            if self._mode == ON:
                self._held = (closing, self._inner.stream_ms)
                return [d for d in decisions if d is not closing]
        elif closing is None and sure >= FINISHED and silence >= QUICK_MS and assess_completeness(self._text).complete:
            self._tell("end", sure, silence)
            if self._early_at is None:
                self._early_at, self._counted.early = silence, self._counted.early + 1
            if self._mode == ON:
                return [*decisions, TurnDecision(closes_turn=True, action="hint.finished", silence_ms=silence)]
        return decisions

    def _held_until(self, decisions: list[TurnDecision]) -> list[TurnDecision]:
        """The rules have ended the turn and it is held. Speech goes on with it; silence ends it a little later."""
        closing, since = self._held
        if any(not d.closes_turn for d in decisions) or self._inner.speaking:
            self._forget()
            return decisions
        waited = self._inner.stream_ms - since
        if waited < HOLD_MS:
            return []
        self._held = None
        return [replace(closing, silence_ms=closing.silence_ms + waited)]

    def _ask(self, sound: np.ndarray, began: float) -> float:
        sure = self._hint(sound)
        log.info("turn hint: finished=%.2f ms=%d", sure, (time.monotonic() - began) * 1000)
        return sure

    def _sure(self) -> float | None:
        if self._answer is None or not self._answer.done() or self._answer.exception() is not None:
            return None
        return self._answer.result()

    def _tell(self, what: str, sure: float, silence_ms: int) -> None:
        if not self._said:
            self._said = True
            log.info("turn hint: %s would=%s finished=%.2f silence_ms=%d", self._mode, what, sure, silence_ms)
