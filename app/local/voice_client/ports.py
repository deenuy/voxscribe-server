"""The voice host's ports on a client: the engine writes, decides and keeps; this machine hears
and speaks.

  EngineDelegate   the reply to a turn: the engine's sentences, in its order, as they arrive.
                   When the engine cannot be reached the reply is UNAVAILABLE_LINE, the one line
                   this client ever says that the engine did not send
  EngineGate       the engine's gate decided every sentence before it was sent. This one lets
                   through exactly those sentences (and UNAVAILABLE_LINE) and nothing else, so no
                   other text can reach the voice, whatever asked for it
  Volume           the voice, as loud as the person asked for
  SessionLedger    a session here is an identifier. What was said is the engine's to keep; this
                   process stores and logs none of it
  build_voice      the Caramel voice with no other voice behind it
"""
from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import numpy as np
from voxscribe.session.ports import (
    GATE_PASS,
    GATE_REFUSE,
    GateDecision,
    ReplyStream,
    TurnRecord,
)

from app.local.voice.clause_splitter import split_into_clauses
from app.local.voice.controls import ControlState
from app.local.voice.host import StreamClock, VoicePorts, current_session
from app.local.voice_client.link import Began, Done, EngineLink, EngineUnavailable, Line, Shown

log = logging.getLogger("app.local.voice_client")

# Said when the engine cannot be reached, or stops answering part way. A fixed line: no engine is
# there to decide one. tests/voice_client checks it against every product's policy pack.
UNAVAILABLE_LINE = "I can't connect right now. Please try again in a moment."

NOT_FROM_ENGINE = "not_from_engine"
CONTROL_ROUTE = "control."      # a turn the engine leaves to the voice: "control.volume_up", ...


# How long a clause may take to start or go on before it is given up. Longer than the engine's own
# four seconds: a laptop also runs everything else the person has open, and with one voice a clause
# given up is an answer nobody hears. Late is better than silent.
VOICE_WAIT_S = 15.0
QUESTION_S = 120.0              # how long the engine takes an answer to a question it put by itself (occasions/answers.py)
VOICE_CLAUSE_S = 30.0


class VoiceUnavailable(RuntimeError):
    """The Caramel voice cannot speak on this machine. The message says why."""


# ── replies ──────────────────────────────────────────────────────────────────


class _NotStarted:
    """No reply is started on words that may still change: a request makes a turn on the engine."""

    def cancel(self) -> None:
        pass

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration


class EngineDelegate:
    def __init__(self, link: EngineLink) -> None:
        self._link = link
        self._sayable: set[str] = set()     # the clauses of what may be said in this turn
        self._session: str | None = None    # the engine's id for the conversation, once it said
        self._asked = False                 # its last sentence was a question
        self._question_until = 0.0          # a question it put by itself waits for an answer until then
        self.end_session = False            # the engine ended the conversation with this reply
        self.control = ""                   # what this turn asks of the voice itself, if anything
        self.look: dict | None = None       # what this turn's answer looks like, for the app
        self.told: tuple[str, ...] = ()     # notifications whose lines are in this turn's answer

    async def warm(self) -> None:
        """Nothing to load here. The connection is opened, so a turn does not wait for it."""
        await self._link.check()

    def speculate(self, partial_text: str, history: Sequence[dict] | None) -> _NotStarted:
        return _NotStarted()

    async def reply(self, turn_text: str, session_id: str, *, turn_id: str | None = None,
                    history: Sequence[dict] | None = None, speculation=None,
                    system_note: str | None = None,
                    system_prefix: str | None = None) -> ReplyStream:
        """History, notes and facts are the engine's: it kept the conversation."""
        self._sayable.clear()
        self._asked = self.end_session = False
        self._question_until = 0.0
        self.control, self.look, self.told = "", None, ()
        return ReplyStream(sentences=self._sentences(turn_text, turn_id), source="engine")

    async def _sentences(self, text: str, turn_id: str | None) -> AsyncIterator[str]:
        count = 0
        events = self._link.turn(text, turn_id=turn_id, session_id=self._session)
        try:
            async for event in events:
                if isinstance(event, Began):
                    self._session = event.session_id
                    continue
                if isinstance(event, Shown):
                    self.look = event.look
                    continue
                if isinstance(event, Done):
                    self._session = event.session_id or self._session
                    self.end_session, self.told = event.end_session, event.told
                    if event.route.startswith(CONTROL_ROUTE):
                        self.control = event.route.removeprefix(CONTROL_ROUTE)
                    continue
                count += 1
                self._asked = event.text.rstrip().endswith("?")
                yield self._allow(event.text)
        except EngineUnavailable as exc:
            log.warning("engine: the reply stopped after %d sentence(s) reason=%s", count,
                        exc.reason)
            self._asked = False
            yield self._allow(UNAVAILABLE_LINE)
        finally:
            await events.aclose()

    async def due_line(self, reminder_id: str) -> Line | None:
        """The engine's line for a reminder or timer that is due, to be said whole and now."""
        line = await self._link.due_line(reminder_id)
        return self._allow(line) if line else None

    async def notice_line(self, notification_id: str) -> Line | None:
        """The same for something in the calendar."""
        line = await self._link.notice_line(notification_id)
        if line and line.endswith("?"):
            self._question_until = time.monotonic() + QUESTION_S
        return self._allow(line) if line else None

    @property
    def asks(self) -> bool:
        """The last reply ended in a question."""
        return self._asked

    def _allow(self, sentence: str) -> str:
        self._sayable.update((sentence, *split_into_clauses(sentence)))
        return sentence

    def may_say(self, clause: str) -> bool:
        return clause in self._sayable

    def awaiting_answer(self, session_id: str) -> bool:
        """The engine asked something, so a one-word "yes" is an answer and not a noise. Also in the
        conversation that opens after a question it put by itself."""
        return self._asked or time.monotonic() < self._question_until

    async def session_closed(self, session_id: str) -> None:
        self._session = None
        self._asked = self.end_session = False
        self._sayable.clear()


class EngineGate:
    fail_closed_phrase = UNAVAILABLE_LINE

    def __init__(self, delegate: EngineDelegate) -> None:
        self._delegate = delegate

    def needs_session_tools(self, sentence: str) -> bool:
        return False

    def check(self, sentence: str, session_tools: Sequence[str] = (), *,
              user_text: str = "") -> GateDecision:
        if self._delegate.may_say(sentence):
            return GateDecision(GATE_PASS)
        return GateDecision(GATE_REFUSE, NOT_FROM_ENGINE, UNAVAILABLE_LINE)


# ── sessions ─────────────────────────────────────────────────────────────────


class SessionLedger:
    async def record_wake(self, **_kw) -> None:
        pass                                # the host has logged its score and its reason

    async def create_session(self, wake_score: float, *, detector: str | None = None,
                             speech_ratio: float | None = None) -> str:
        return str(uuid.uuid4())

    async def add_segment(self, session_id: str, segment) -> None:
        pass

    async def begin_turn(self, session_id: str, turn_n: int, text: str) -> TurnRecord:
        return TurnRecord(session_id=session_id, turn_n=turn_n, turn_id=str(uuid.uuid4()))

    async def session_tools(self, session_id: str) -> list[str]:
        return []

    async def turn_receipts(self, session_id: str, turn_id: str | None) -> list[str]:
        return []

    async def add_turn(self, turn: TurnRecord, outcome, *, turn_end_ms: int,
                       asr_final_ms: int | None = None, interruption=None) -> None:
        pass

    async def close_session(self, session_id: str) -> None:
        pass


# ── the voice ────────────────────────────────────────────────────────────────


class Volume:
    """The talker, louder or quieter as asked for in this conversation. Held within full scale."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self._level = ControlState()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def reset(self) -> None:
        self._level = ControlState()

    def apply(self, control: str) -> bool:
        """Do what a control asks. False when this voice cannot (it has one pace)."""
        change = {"volume_up": self._level.apply_volume_up,
                  "volume_down": self._level.apply_volume_down}.get(control)
        if change is not None:
            change()
        return change is not None or control == "hold"

    def _scaled(self, pcm: np.ndarray) -> np.ndarray:
        level = self._level.volume
        return pcm if level == 1.0 else np.clip(pcm * np.float32(level), -1.0, 1.0)

    async def stream(self, text: str):
        source = self._inner.stream(text)
        try:
            async for chunk in source:
                yield self._scaled(chunk)
        finally:
            await source.aclose()

    async def synthesize(self, text: str) -> np.ndarray:
        return self._scaled(await self._inner.synthesize(text))

    async def fixed(self, phrase: str) -> np.ndarray:
        return self._scaled(await self._inner.fixed(phrase))


class _NoOtherVoice:
    """Stands where the engine keeps its older voice. It has nothing to say."""

    async def warm(self) -> None:
        pass

    async def stream(self, text: str):
        return
        yield                               # an async generator that yields nothing

    async def line(self, text: str) -> np.ndarray:
        return np.zeros(0, dtype=np.float32)

    fixed = line


def build_voice(settings):
    """The Caramel talker. Raises VoiceUnavailable when it cannot run on this machine; whether it
    loads is known after warm() (`wait_ready`). One voice speaks, or none does."""
    from functools import partial

    from app.local.voice import expression, voice_provider
    from app.local.voice.adapters.tts_caramel import CaramelTalker

    reason = voice_provider.preflight(settings)
    if reason:
        raise VoiceUnavailable(reason)

    def chosen() -> tuple[str, float]:
        session = current_session()         # the person's choice, fixed as the session opened
        return (session.voice_id if session is not None else "", 1.0)

    return CaramelTalker(
        weights_dir=voice_provider.weights_dir(settings), fallback=_NoOtherVoice(),
        voice=settings.caramel_voice, voices_dir=settings.caramel_voices_dir or None,
        memory_limit_gb=float(settings.caramel_memory_limit_gb), get_voice_speed=chosen,
        chunk_timeout_s=VOICE_WAIT_S, clause_min_s=VOICE_CLAUSE_S,
        pronounce=partial(expression.voice_text, provider=voice_provider.CARAMEL, natural=True))


def default_voices_dir(home: Path | None = None) -> str:
    """The folder of added voices, when this machine has one."""
    folder = (home or Path.home()) / ".voxscribe" / "caramel" / "voices"
    return str(folder) if (folder / "voices.json").is_file() else ""


def build_ports(settings, link: EngineLink) -> VoicePorts:
    """The production ports, with the recognizer and the wake detector loaded and run once. Call
    off the event loop. The microphone stays closed until the host is armed."""
    import os

    from app.local.audio_engine import AudioEngine
    from app.local.providers import LocalASRProvider
    from app.local.voice.adapters import audio_portaudio
    from app.local.voice.adapters.asr_whisper import WhisperRecognizer
    from app.local.voice.adapters.speech_heuristic import HeuristicSpeech
    from app.local.voice.wake_setup import make_detector

    voice = build_voice(settings)
    recognizer = WhisperRecognizer(
        LocalASRProvider(settings.asr_model, settings.asr_device, settings.asr_compute_type),
        settings)
    recognizer.warm()
    wake = make_detector(transcribe=recognizer.confirm_words)
    speech = HeuristicSpeech(settings.end_of_turn_pause_s)
    second = np.zeros(audio_portaudio.CAPTURE_RATE, dtype=np.float32)
    speech.reset()                          # loads the turn detector
    speech.voice_ratio(second)              # and the voice check
    for frame in np.split(second[:12_800], 10):
        wake.score(frame)
    wake.reset()

    audio = AudioEngine(
        capture_device=os.environ.get("VOXSCRIBE_CAPTURE_DEVICE") or None,
        playback_device=os.environ.get("VOXSCRIBE_PLAYBACK_DEVICE") or None,
        echo_cancellation=settings.aec_enabled,
        noise_suppression=settings.noise_suppress_enabled, echo_guard=settings.voice_echo_guard)
    delegate = EngineDelegate(link)
    return VoicePorts(
        audio_in=audio_portaudio.PortAudioIn(audio, owned=True),
        audio_out=audio_portaudio.PortAudioOut(audio), wake=wake, recognizer=recognizer,
        talker=Volume(voice), delegate=delegate, speech=speech, gate=EngineGate(delegate),
        store=SessionLedger(), clock=StreamClock(mono=audio_portaudio.monotonic_ms))
