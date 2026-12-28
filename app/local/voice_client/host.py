"""The voice host on a client: the same listening, turn-taking, interruption and playback, with the
engine's word final on what is said and on when a conversation ends.

What differs from the host on the engine's own machine, and why:

  - Nothing is said that the engine did not send (VOX-RPL-013). No thinking line, no farewell and no
    "got it" of its own: a closing phrase and a spoken control are turns like any other, and the
    engine answers them. "Hold on" stays here, because it is answered with a sound.
  - A conversation also ends when the engine says so (`endSession`). "Louder" and "quieter" come
    back from the engine as something for the voice to do; a sound says it was done, or that this
    voice cannot do it (Caramel has one pace).
  - The acknowledgement cue waits a moment and is left out when the person is already talking.
    Capture is muted while a cue sounds, about a second. Played the instant the phrase is
    recognised, in the middle of "hey vox, how are you", it covered the rest of the question.
  - The host starts off and opens the microphone when it is armed or a conversation is started by
    hand, and closes it afterwards. Armed is said once the microphone is open, never before.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import replace

from app.local.voice import host as base
from app.local.voice.controls import ControlIntent
from app.local.voice.expression import PLAIN
from app.local.voice.host import (
    CHIME_ACK,
    CHIME_ERR,
    RMS_FLOOR,
    DeviceUnavailable,
    SessionBinding,
    SessionInProgressError,
    SessionScope,
    SessionSettings,
    VoiceConfig,
    VoiceHost,
    VoicePorts,
    WakeState,
)

log = logging.getLogger("app.local.voice_client")

ACK_QUIET_S = 0.45              # the cue plays when the person says nothing for this long
ACK_TALKING_CHUNKS = 3          # 32 ms chunks with a voice in them, within that time: no cue
ACK_OVER_ROOM = 4.0             # a voice is this many times louder than the room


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
                 publish: Callable[[str, dict], None], scope: ClientScope | None = None) -> None:
        super().__init__(replace(config, expressiveness=PLAIN), ports=ports, publish=publish,
                         scope=scope or ClientScope())
        self._armed_at_start = False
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

    async def run_session(self, audio_q, **kw) -> None:
        try:
            await super().run_session(audio_q, **kw)
        finally:
            self.ports.talker.reset()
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

    async def _acknowledge(self) -> None:
        audio_in = self.ports.audio_in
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
        except asyncio.TimeoutError:
            return                      # nothing arrives: a cue would hide that
        finally:
            audio_in.unsubscribe(q)
        if self._open is not None and not self._open.stop_requested:
            await self.ports.audio_out.play_file(CHIME_ACK)

    # ------------------------------------------------------------------ the engine's word

    async def _turn(self, *args, **kw) -> bool:
        goes_on = await super()._turn(*args, **kw)
        control, self.ports.delegate.control = self.ports.delegate.control, ""
        if control and goes_on:
            done = self.ports.talker.apply(control)
            await self.ports.audio_out.play_file(CHIME_ACK if done else CHIME_ERR)
        return goes_on and not self.ports.delegate.end_session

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

    async def _warm_lines(self, p: VoicePorts) -> None:
        """This client has no lines of its own to prepare."""
