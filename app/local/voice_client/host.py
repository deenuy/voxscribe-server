"""The voice host on a client: the same listening, turn-taking, interruption and playback, with the
engine's word final on what is said and on when a conversation ends.

What differs from the host on the engine's own machine, and why:

  - Nothing is said that the engine did not send (VOX-RPL-013). No thinking line, no farewell and no
    "got it" of its own: a closing phrase and a spoken control are turns like any other, and the
    engine answers them. "Hold on" stays here, because it is answered with a sound.
  - A conversation also ends when the engine says so (`endSession`). "Louder" and "quieter" come
    back from the engine as something for the voice to do; a sound says it was done, or that this
    voice cannot do it (Caramel has one pace).
  - The end of the wake phrase is not the start of the request. The recognizer puts the end of
    "vox" up to a quarter of a second early, and what was left of it opened the first turn, was
    heard as a word ("box", "relax") and closed the turn before the question was asked.
  - The acknowledgement cue waits a moment, is left out when the person is already talking, and
    gives way when they start. Capture is muted while a cue sounds, about a second. Played the
    instant the phrase is recognised, in the middle of "hey vox, how are you", it covered the rest
    of the question.
  - A reminder or timer that comes due is said here when the room allows it. The engine gives its
    line once, so it is asked for only at that moment, and is told whether it was played to its end.
  - After a question that Vox put by itself it can listen for the answer for eight seconds, without the
    wake phrase. Only when the person turned that on: the engine says so with the line. It is a
    conversation like any other for the app, so it is seen while it is open, and it ends after the
    answer, unless the reply asks something back.
  - The host starts off and opens the microphone when it is armed or a conversation is started by
    hand, and closes it afterwards. Armed is said once the microphone is open, never before.
"""
from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace

import numpy as np

from app.local.voice import host as base
from app.local.voice.controls import ControlIntent
from app.local.voice.expression import PLAIN
from app.local.voice.host import (
    CHIME_ACK,
    CHIME_ERR,
    RMS_FLOOR,
    DeviceUnavailable,
    Initiated,
    InitiatedResult,
    SessionBinding,
    SessionInProgressError,
    SessionScope,
    SessionSettings,
    VoiceConfig,
    VoiceHost,
    VoicePorts,
    WakeState,
)
from app.local.voice_client.levels import Levels

log = logging.getLogger("app.local.voice_client")

ACK_QUIET_S = 0.45              # the cue plays when the person says nothing for this long
ACK_TALKING_CHUNKS = 3          # 32 ms chunks with a voice in them, within that time: no cue
ACK_OVER_ROOM = 4.0             # a voice is this many times louder than the room
PHRASE_TAIL_S = 0.65            # how long the rest of the phrase can sound after its reported end
PHRASE_PAUSE_S = 0.25           # quiet this long is a pause; the stop inside "vox" is half of it
PHRASE_PAUSE_END_S = 0.15       # the same, where the audio heard so far ends in it
NOTICE_QUIET_S = 2.0            # somebody is talking: the engine asks again later, it does not wait here
PHRASE_QUIET = 0.06             # quiet: under this share of the loudest sound before it


@dataclass(frozen=True)
class Notice(Initiated):
    """A line about something in the calendar: said only when `why_not` has no reason against it."""

    why_not: Callable[[], str | None] = lambda: None


def without_phrase_tail(audio: np.ndarray, room: float = 0.0) -> np.ndarray:
    """`audio` without the rest of the wake phrase, when a pause follows it: sound that ends within
    PHRASE_TAIL_S and is then followed by quiet. `room` is the room's own level (RMS).

    Someone who runs on without a pause keeps every word, and the rest of the phrase in front of
    them does no harm: the recognizer hears the sentence. All this can cost is a request that is
    one short word, and one word is not answered anyway (VOX-WAK-006)."""
    step = base.SAMPLE_RATE // 50
    level = [base._rms(audio[i:i + step]) for i in range(0, len(audio) - step + 1, step)]
    loudest, quiet_from = 0.0, None
    for i, now in enumerate(level):
        if now >= max(PHRASE_QUIET * loudest, 2 * room):
            loudest, quiet_from = max(loudest, now), None
        elif quiet_from is None:
            quiet_from = i
        if quiet_from is None:
            if i * step >= PHRASE_TAIL_S * base.SAMPLE_RATE:
                return audio
            continue
        needed = PHRASE_PAUSE_END_S if i == len(level) - 1 else PHRASE_PAUSE_S
        if (i + 1 - quiet_from) * step >= needed * base.SAMPLE_RATE:
            return audio[quiet_from * step:]
    return audio


@functools.lru_cache(maxsize=4)
def cue_audio(path: str, rate: int) -> np.ndarray:
    """The cue at `path` as the audio engine plays it, up to where it can be heard."""
    import soundfile as sf

    from app.local.voice.adapters.audio_portaudio import cue_audible_ms
    from app.local.voice.speech_dsp import Decimator

    pcm, own = sf.read(path, dtype="float32", always_2d=True)
    pcm = pcm[:cue_audible_ms(path) * own // 1000].mean(axis=1)
    if own == rate:
        return pcm
    down = Decimator(own, rate)
    return np.concatenate([down.process(pcm), down.flush()]).astype(np.float32)


class ClientScope(SessionScope):
    """The person's assistant settings, as the engine last gave them. A session never waits for
    the network to open."""

    def __init__(self) -> None:
        self.settings = SessionSettings()

    async def prepare(self, binding: SessionBinding) -> SessionSettings:
        return self.settings

    def take(self, assistant: dict) -> None:
        """The engine's answer to GET /v1/assistant/profile; a field of the wrong type is left."""
        voice, phrases = assistant.get("voice_id"), assistant.get("end_phrases")
        self.settings = SessionSettings(
            voice_id=voice if isinstance(voice, str) else "",
            end_phrases=tuple(p for p in phrases if isinstance(p, str))
            if isinstance(phrases, list) else ())


class ClientHost(VoiceHost):
    def __init__(self, config: VoiceConfig, ports: VoicePorts, *,
                 publish: Callable[[str, dict], None], scope: ClientScope | None = None,
                 report: Callable[[str, str, str | None], None] | None = None) -> None:
        def tell(kind: str, data: dict) -> None:
            # The words are said one after another; what they look like goes to the app with the first of them.
            if kind == "wake.reply" and data.get("phase") != "thinking" and data.get("text") and (look := getattr(ports.delegate, "look", None)):
                data = data | {"look": look}
            publish(kind, data)

        super().__init__(replace(config, expressiveness=PLAIN), ports=ports, publish=tell,
                         scope=scope or ClientScope())
        self._listen_after = False      # the engine's word with the last line: listen for the answer
        self._report = report or (lambda _notification, _state, _reason: None)
        self._armed_at_start = False
        self._unasked = False           # the conversation was opened by Vox, to hear an answer
        self._by_hand = False           # the microphone is open for one conversation only

    # ------------------------------------------------------------------ the microphone

    def arm(self) -> bool:
        if self.state in (WakeState.ARMED, WakeState.LISTENING):
            return False
        # The loop opens the microphone and says armed then, or says what is missing.
        self.set_state(self._resting_state())
        return True

    async def start_now(self) -> str | None:
        if self.state == WakeState.LISTENING or self._claimed:
            raise SessionInProgressError("a voice session is already running")
        problem = self._state["problem"]
        if self.state != WakeState.OFF:
            if problem:
                raise DeviceUnavailable(problem)
            return await self.trigger()
        self._by_hand = True
        try:
            await self.ports.audio_in.start()
            return await self.trigger()
        except BaseException:
            self._by_hand = False
            await self.ports.audio_in.stop()
            raise

    @property
    def in_conversation(self) -> bool:
        """Whether one is open or opening."""
        return self.state == WakeState.LISTENING or self._claimed or self._open is not None

    async def rest_microphone(self) -> None:
        """Close the microphone, unless the wake phrase or a conversation needs it."""
        if self.state == WakeState.OFF and not self.in_conversation:
            await self.ports.audio_in.stop()

    async def run_session(self, audio_q, **kw) -> None:
        levels = Levels(self.ports, self._publish, muted=lambda: self.muted)
        levels.start()
        try:
            await super().run_session(audio_q, **kw)
        finally:
            await levels.stop()
            self.ports.talker.reset()
            self._unasked = False
            if self._by_hand:
                self._by_hand = False
                await self.ports.audio_in.stop()

    # ------------------------------------------------------------------ the first words

    def _play_cue(self, path: str) -> asyncio.Task:
        if path != CHIME_ACK:
            return super()._play_cue(path)
        task = asyncio.create_task(self._acknowledge(), name="voice-cue")
        self._cues.add(task)
        task.add_done_callback(self._cues.discard)
        return task

    def _after_phrase(self, audio: np.ndarray) -> np.ndarray:
        room = self._room.sample()
        return without_phrase_tail(audio, base._rms(room) if room is not None else 0.0)

    async def _acknowledge(self) -> None:
        audio_in, out = self.ports.audio_in, self.ports.audio_out
        room = self._room.sample()
        voice = max(RMS_FLOOR, ACK_OVER_ROOM * base._rms(room)) if room is not None else RMS_FLOOR
        q = audio_in.subscribe()
        talking, heard_s = 0, 0.0
        try:
            while heard_s < ACK_QUIET_S:
                chunk = await asyncio.wait_for(q.get(), timeout=ACK_QUIET_S)
                heard_s += len(chunk) / base.SAMPLE_RATE
                talking += base._rms(chunk) > voice
                if talking >= ACK_TALKING_CHUNKS:
                    log.info("voice host: no acknowledgement cue, the person is talking")
                    return
            if self._open is None or self._open.stop_requested:
                return
            # Through the audio engine, not the system's player: the canceller takes the cue out
            # of capture, so a voice over it is heard, and it can be stopped.
            cue = await asyncio.to_thread(cue_audio, CHIME_ACK, self.ports.talker.sample_rate)
            await out.play(cue, self.ports.talker.sample_rate)
            talking = 0
            while out.is_playing or audio_in.capture_muted():
                chunk = await asyncio.wait_for(q.get(), timeout=ACK_QUIET_S)
                talking = talking + 1 if base._rms(chunk) > voice else 0
                if talking >= ACK_TALKING_CHUNKS:
                    out.stop_playback()         # which also ends the mute
                    log.info("voice host: the cue gave way, the person is talking")
                    return
        except asyncio.TimeoutError:
            return                      # nothing arrives: a cue would hide that
        finally:
            audio_in.unsubscribe(q)

    # ------------------------------------------------------------------ the engine's word

    async def _turn(self, *args, **kw) -> bool:
        try:
            goes_on = await super()._turn(*args, **kw)
        finally:
            self.ports.delegate.turn_over()         # nothing that was begun early outlives its turn
        control, self.ports.delegate.control = self.ports.delegate.control, ""
        if control and goes_on:
            done = self.ports.talker.apply(control)
            await self.ports.audio_out.play_file(CHIME_ACK if done else CHIME_ERR)
        if self._unasked and not self.ports.delegate.asks and not (self._open is not None and self._open.ignored):
            return False                # answered, and nothing was asked back. A noise is no answer: the eight seconds go on
        return goes_on and not self.ports.delegate.end_session

    async def _reply(self, *args, **kw):
        result = await super()._reply(*args, **kw)
        told, self.ports.delegate.told = self.ports.delegate.told, ()
        for notification in told:           # what came due before is said after a reply: heard with it, or not
            cut = result.interruption is not None
            self._report(notification, "refused" if cut else "said", "interrupted" if cut else None)
        return result

    def _control_intent(self, turn_text: str):
        intent = super()._control_intent(turn_text)
        return intent if intent is ControlIntent.HOLD else ControlIntent.NONE

    async def _farewell(self, p: VoicePorts, session, session_id: str, turn_n: int,
                        turn_text: str, *, history, turn_end_ms: int, asr_final_ms: int | None,
                        audio_q) -> None:
        """A closing phrase: the engine's answer to it, then the conversation ends."""
        turn = {"meetingId": session_id, "turn": turn_n, "userText": turn_text}
        self._publish("wake.reply", turn | {"phase": "thinking", "text": ""})
        result = await self._reply(session_id, turn_n, turn_text, turn_end_ms=turn_end_ms,
                                   asr_final_ms=asr_final_ms, audio_q=audio_q)
        self._publish("wake.reply", turn | {"phase": "done", "text": result.text,
                                            "interrupted": result.interruption is not None})

    # ------------------------------------------------------------------ what came due

    async def say_due(self, reminder_id: str) -> bool:
        """Say the engine's line for an item that is due, if and when it may be said here. False
        when it was not: then it is still the engine's, which gives it with the first reply of the
        next conversation. Nothing is said with the assistant turned off, or with no speaker."""
        if self.state not in (WakeState.ARMED, WakeState.LISTENING):
            return False
        result = await self.speak_initiated(Initiated(reminder_id, None, ""))
        return result.spoken

    async def say_notice(self, notification_id: str, why_not: Callable[[], str | None]) -> str | None:
        """Say the engine's line about something in the calendar. None when it was fetched and begun, and
        reported on here; otherwise the reason it was not, which is the caller's to report. `why_not` is
        asked at once and again when the room is quiet, right before the line is fetched."""
        if (reason := why_not()) is not None:
            return reason
        if not await self._quiet_room(NOTICE_QUIET_S):
            return "person_speaking"
        self._listen_after = False
        result = await self.speak_initiated(Notice(notification_id, None, "", why_not=why_not))
        if result.spoken and result.whole and self._listen_after and self.state == WakeState.ARMED:
            await self._hear_answer()
        return result.reason if not result.spoken and result.owed else None

    async def _closing_cue(self, p: VoicePorts) -> None:
        if not self._unasked:           # nobody answered, and nobody asked for this conversation: it ends in silence
            await super()._closing_cue(p)

    async def _hear_answer(self) -> None:
        """Open a conversation without the wake phrase. With no word in FIRST_TURN_WAIT_S it closes by itself."""
        self._unasked = True
        log.info("voice host: listening for an answer")
        self._publish_state(WakeState.LISTENING)        # seen before it hears anything
        await self.trigger()

    async def _say_initiated(self, p: VoicePorts, u: Initiated, **kw):
        if isinstance(u, Notice):
            if (reason := u.why_not()) is not None:
                return InitiatedResult(False, True, reason, whole=False), None
            line = await p.delegate.notice_line(u.item_id)
        else:
            line = await p.delegate.due_line(u.item_id)
        if line is None:
            return InitiatedResult(False, False, "nothing_to_say", whole=False), None
        self._listen_after = line.listen
        result, pre_roll = await super()._say_initiated(p, replace(u, line=line), **kw)
        if (notification := line.notification) is not None:
            whole = result.spoken and result.whole
            self._report(notification, "said" if whole else "refused",
                         None if whole else "interrupted" if result.spoken else result.reason)
        return result, pre_roll

    async def _warm_lines(self, p: VoicePorts) -> None:
        """This client has no lines of its own to prepare."""
