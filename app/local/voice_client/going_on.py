"""Words at the two edges of a turn that used to go wrong: what is left of the wake phrase before it, and a second half after it.

    without_wake_rest(text)     "box what time is it in Tokyo?": the recognizer made a word of the end of "hey vox", and no rule knew the question
    GoingOn                     somebody says "I would like to know", thinks for two seconds, and goes on while the answer to the first half is
                                being prepared. Nothing sounds yet, so nothing was watched, and the second half was thrown away.
                                The engine says whether the first half may be taken back (turns/taken_back.py): what it did is not done twice
"""
from __future__ import annotations

import asyncio
import logging
import re

import numpy as np

from app.local.voice.barge_in import BARGE_IN_POLL_S, is_listening

log = logging.getLogger("app.local.voice_client")

_HEARD_AS = r"(?:hey|hay|okay|ok)?\W*\b(?:%s)\b[\s,.!?]*"
_OURS = re.compile("^" + _HEARD_AS % "vox|wox|vaux|vocs|voks" + r"(?=\w)", re.IGNORECASE)
# Real words too, so they go only where a question or a request begins right after them. "Fox hunting" and "box it up" stay.
_ALSO_WORDS = re.compile(r"^\W*(?:(?:hey|hay)\W+)?(?:box|fox|walks|works|woks)\s+(?=(?:what(?:'s|’s)?|when|where|who(?:'s|’s)?|whose|why|which|how"
                         r"|tell me|show me|give me|remind me|set|play|(?:can|could|will|would) you|do you|let's|let’s|i(?:'d|’d| would) like|i want|please)\b)", re.IGNORECASE)

ALONG_MS = 600                  # the answer sounds already: this much longer, and then the watch for interruptions has it
VOICE_MS = 250                  # somebody is talking, and it was no cough
END_MS, LONGEST_MS = 600, 10_000        # a second half that is no part of the question: the answer waits until it is said
TAIL_MS = 480                   # kept from before the first sound of it
KEEP_MS = 20_000
_NOT_SAID = frozenset(("you", "thank you", "thanks", "bye", "so"))      # what the recognizer writes for a sound without words


def without_wake_rest(text: str) -> str:
    """The first words after the wake phrase, without what is left of it."""
    rest = _OURS.sub("", text, count=1)
    if rest == text:
        rest = _ALSO_WORDS.sub("", text, count=1)
    return rest[:1].upper() + rest[1:] if rest != text and rest.strip() else text


def joined(first: str, second: str) -> str:
    return f"{first.rstrip(' .,?!…')} {second.strip()}"


class GoingOn:
    """Listens from the end of a turn until its answer has a sound."""

    def __init__(self, rate: int, voice: float) -> None:
        self._ms, self._voice = 1000 / rate, voice
        self._held: list[np.ndarray] = []
        self._from: int | None = None       # the chunk where the voice began
        self._spoken = self._since = 0.0    # voice in this burst, and quiet after it
        self._asked = self._along = 0.0

    def _take(self, chunk) -> None:
        x = np.asarray(chunk, dtype=np.float32)
        ms = len(x) * self._ms
        self._held.append(x)
        if x.size and float(np.sqrt(np.mean(np.square(x)))) > self._voice:
            self._from = len(self._held) - 1 if self._from is None else self._from
            self._spoken, self._since = self._spoken + ms, 0.0
        else:
            self._since += ms
            if self._since > 400 and self._spoken < VOICE_MS:
                self._from, self._spoken = None, 0.0        # a click
        if self._from is None and len(self._held) * ms > KEEP_MS:
            del self._held[0]

    def sound(self) -> np.ndarray:
        first = self._from or 0
        before = int(TAIL_MS / (len(self._held[0]) * self._ms)) if self._held and len(self._held[0]) else 0
        return np.concatenate(self._held[max(0, first - before):])

    async def to_the_end(self, audio_q, *, stopped) -> np.ndarray:
        """The same with what they still say, until they are quiet for a moment."""
        waited = 0.0
        while self._since < END_MS and waited < LONGEST_MS and not stopped():
            try:
                chunk = await asyncio.wait_for(audio_q.get(), timeout=BARGE_IN_POLL_S)
            except asyncio.TimeoutError:
                waited += BARGE_IN_POLL_S * 1000
                continue
            self._take(chunk)
            waited += len(chunk) * self._ms
        return self.sound()

    async def heard(self, audio_q, recognizer, *, sounds, over, stopped) -> np.ndarray | None:
        """What they said since the turn ended, when there are words in it. None: nobody went on. `sounds()`: the answer can be heard, `over()`:
        there is no answer any more, `stopped()`: the conversation ends or the microphone is muted. A recognizer that fails says that nobody did."""
        listen = getattr(recognizer, "confirm_words", None)
        words: asyncio.Future | None = None
        if listen is None:
            return None
        try:
            while not stopped():
                talking = self._spoken >= 64 and self._since < 200
                if words is None and (over() or sounds() and (not talking or self._along > ALONG_MS)):
                    return None
                if words is not None and words.done():
                    said = " ".join(w.word.strip() for w in words.result()).strip()
                    plain = re.sub(r"[^a-z' ]", "", said.lower()).strip()
                    if plain and plain not in _NOT_SAID and not is_listening(said):
                        log.info("voice host: they went on before the answer began ms=%d", int(self._spoken))
                        return self.sound()
                    words = None
                    if over() or sounds():
                        return None
                try:
                    chunk = await asyncio.wait_for(audio_q.get(), timeout=BARGE_IN_POLL_S)
                except asyncio.TimeoutError:
                    continue
                self._take(chunk)
                self._along += len(chunk) * self._ms if sounds() else 0.0
                if words is None and self._spoken >= VOICE_MS and self._spoken >= self._asked + VOICE_MS:
                    self._asked = self._spoken
                    words = asyncio.ensure_future(asyncio.to_thread(listen, self.sound()))
        except Exception as exc:  # noqa: BLE001 - the answer to the first half is then said, as without this
            log.warning("voice host: what was said before the answer could not be looked at: %s", type(exc).__name__)
        return None
