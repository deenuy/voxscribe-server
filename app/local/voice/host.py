"""Voice host: wires the ten ports of voxscribe.session to server adapters and runs the cascade.

Enabled with --wake; replaces the old monolithic wake loop. The host owns the voice state
machine (off, armed, listening, error) and the five-stage cascade:

  capture    AudioIn delivers 32 ms float32 chunks to this host's subscriber queue
  recognize  armed: the two-stage wake gate (detector patience, voice check, recognizer
             confirm) over 80 ms frames; listening: a recognizer stream per turn, run as its own
             task so recognition overlaps capture
  turn       Speech decides when the turn ends; it is ticked with stream time from the Clock
             (samples fed this turn), never engine uptime, and a ClockDomainError is logged
  reply      the Delegate produces sentences; voxscribe.session.stages.reply gates each one
             before the Talker synthesises it
  playback   AudioOut plays the audio; while it plays (and for the echo guard tail) capture is
             muted from the turn stage and the wake gate does not run
  barge-in   while a reply generates and plays, capture energy (echo-cancelled, T12) is read by
             the BargeInDetector: an interruption stops playback and generation, the stored turn
             and the history keep only the clauses that were heard, the interjection becomes the
             next turn, and that turn's prompt says not to repeat the heard part. A backchannel
             keeps the floor. Off when capture is not echo-cancelled (see voice/barge_in.py)

This is the only module in app/local/voice that knows which adapter backs each port, and it
imports them only in build_ports(). Everything else goes through the Protocols.

After turn close (T10): the end cue plays as a background task and the final decode starts at once,
bounded by FINALIZE_TIMEOUT_MS; past it the reply starts on the turn's stable partial (drift gated)
and the late decode is stored before the session closes. Before any reply the speech guard (T03)
drops chime echoes, one-word turns, too little audio and decodes Whisper scores as not speech; on
turn 1 that is a silent close and no meeting is left behind. Cues are muted from capture by the
AudioOut adapter, except the pre-roll, which predates the acknowledgement chime.

Also carried over: quiet hours (a wake inside the window is recorded as rejected and nothing is
played or opened), the capture watchdog hook (after a stream reopen the gate is reset on the next
frame), the debug trigger (behind --debug-trigger, see routers/wake.py), barge-in while armed
(the playback-ratio rule, BARGE_RATIO), multi-turn conversations with stop phrases, and the
speculative reply start with its drift rule.
No transcript text, audio or prompt is logged.

End and Mute from the app (routers/wake.py). end_session() stops playback at once and asks the
session to stop; the session closes through the path a spoken stop phrase takes (the turn returns
False and the conversation's finally closes the session row), and a reply in progress ends the way
a barge-in ends one, so its gate records and stored turn say how much was heard. The wake listener
goes back to what it was. set_muted() keeps the session open while captured audio is dropped
before the recognizer and the turn detector, so nothing reaches the model; a muted session is not
ended by the idle timeout until MUTE_HOLD_S has passed. Mute ends with the session.

A session belongs to someone (PL05). SessionBinding says who and what a session is for (tenant,
product, device); SessionContext is the one object per session that carries it, the profile
version in force and the turn state. The host enters the binding's scope while it is armed and
the session's scope for the length of a session, through the SessionScope it was given, so every
store write and every event of the session happens inside it and the tasks the session starts
inherit it. With tenant isolation on, a host with no tenant bound does not arm and opens no
session (SessionTenantRequiredError); there is no shared schema to fall back to.
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime
import logging
import os
import re
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from enum import Enum

import numpy as np
from voxscribe.session.ports import (
    GATE_PASS,
    AudioIn,
    AudioOut,
    ClockDomainError,
    Delegate,
    Gate,
    Recognizer,
    SessionStore,
    Speech,
    Talker,
    TranscriptSegment,
    TurnDecision,
    WakeDetector,
)
from voxscribe.session.ports import ReplyStream
from voxscribe.session.stages.reply import speak_reply
from voxscribe.wake.gate import ASR_CONFIRM_PHRASE, FRAME_SAMPLES, GateConfig, WakeGate

from app.local.voice.barge_in import (
    BACKCHANNEL,
    BARGE_IN,
    BARGE_IN_POLL_S,
    BARGE_IN_PRE_ROLL_MS,
    OVERLAP,
    BargeInDetector,
    HeardReply,
    Interruption,
    interruption_note,
    is_self_echo,
)

log = logging.getLogger("app.local.wake")
log_tts = logging.getLogger("app.local.tts")

# app.local.voice.controls and app.local.voice.memory are imported lazily inside the methods
# that use them so that this module satisfies the boundary test (no top-level app.* imports).

SAMPLE_RATE = 16_000
CHUNK_FRAMES = 512              # 32 ms at 16 kHz, the capture block
RMS_FLOOR = 0.005
SILENCE_S = 6.0                 # end-of-turn silence when the turn detector is unavailable
CAP_S = 300.0                   # hard cap per turn
CONV_IDLE_S = 20.0              # how long to wait for the next turn of a conversation
# A session ends after this long listening with no usable speech, however loud the room
# (PL61; config VOXSCRIBE_VOICE_NO_SPEECH_LIMIT_S). Only recognised speech extends a wait.
NO_SPEECH_LIMIT_S = 120.0
FIRST_TURN_GRACE_S = 2.0        # first turn: SILENCE_S plus this before giving up
# First turn: how long a person has to begin, never less than this. It applies only while nothing
# has been recognised; once the person has said something the turn ends on their pause, and the
# wait is the conversation's (conv_idle_s from the last words recognised), as in later turns.
FIRST_TURN_WAIT_S = 8.0
IDLE_SPEECH_RMS_FACTOR = 4      # audio this far above RMS_FLOOR counts as a voice in the room
QUEUE_POLL_S = 0.5              # a capture gap this long ends the turn as timed out
TICK_EVERY_FRAMES = 5           # poll the turn detector for a pause every this many chunks
TURN_RING_S = 60.0              # capture held for the recognizer, oldest dropped beyond this
# The room as it sounds when nobody speaks, for the turn detector to settle on before each turn
# (RoomTone): the quietest ROOM_TONE_CHUNKS of the last ROOM_HISTORY_CHUNKS heard.
ROOM_TONE_CHUNKS = 25           # 0.8 s, the detector's settling length
ROOM_HISTORY_CHUNKS = 125       # 4 s
RECOGNIZE_DRAIN_TIMEOUT_S = 120.0
BARGE_RATIO = 2.5               # mic_rms / playback_rms above this stops playback while armed
MIN_PLAYBACK_RMS = 1e-6
SPEC_MIN_WORDS = 4              # do not start the reply model early on fewer words than this
ARMED_POLL_S = 0.25
CRASH_RESET_S = 1.0             # after an unhandled failure; doubles while it keeps failing
CRASH_RESET_MAX_S = 60.0
CRASH_FORGET_S = 60.0           # a loop that ran this long before failing starts again at 1 s
DEVICE_RETRY_S = 3.0            # how often a missing microphone or speaker is looked for again
TRIGGER_POLL_S = 0.1
TRIGGER_POLL_TRIES = 20
MUTE_HOLD_S = 300.0             # a muted session is not ended by the idle timeout for this long
END_WAIT_S = 2.0                # end_session() waits at most this long for the session to close
END_POLL_S = 0.02
# Lines the device says on its own (a reminder or timer that came due, PL46): it waits for the
# room to be this quiet first, polling at INITIATED_POLL_S, for at most INITIATED_HOLD_S; past
# that it says nothing and the item is a notification, spoken at the next session.
INITIATED_QUIET_S = 1.0
INITIATED_POLL_S = 0.1
INITIATED_HOLD_S = 30.0
INT16_SCALE = 32767

CHIME_ACK = "/System/Library/Sounds/Glass.aiff"
CHIME_DUE = "/System/Library/Sounds/Ping.aiff"     # before a reminder or timer that came due
CHIME_END = "/System/Library/Sounds/Pop.aiff"
CHIME_ERR = "/System/Library/Sounds/Basso.aiff"
# A session that ended on its own, because a wait ran out: the person hears that the assistant
# has stopped listening, and that the next thing they say needs the wake phrase again.
CHIME_CLOSED = "/System/Library/Sounds/Bottle.aiff"

# Fast finalize (T10): the end cue never blocks the final decode, and the final decode is given
# this long after turn close; past it the turn's stable partial is used and the final decode is
# stored when it lands.
FINALIZE_TIMEOUT_MS = 2000
# With nothing recognised yet there is nothing to answer in the decode's place, so the decode
# is waited for this much longer before the turn is taken to hold no words. A slow answer is
# a fault; a person's words thrown away is a worse one (room session of 2026-12-26: two turns
# were dropped as empty and their transcripts landed moments later).
FINALIZE_NO_PARTIAL_MS = 8000
# A partial is stable when it revises at most this share of the words the previous partial had
# (words appended after them are new speech, not drift).
DRIFT_GATE_THRESHOLD = 0.15

# Speech guard (T03): a turn is answered only if it looks like a person spoke. Whisper hears the
# acknowledgement chime as one of CHIME_TRANSCRIPTS.
CHIME_TRANSCRIPTS = frozenset({"beep", "boop", "bing", ""})
MIN_REPLY_WORDS = 2
MIN_AUDIO_MS = 500              # unmuted audio the turn must hold
MAX_NO_SPEECH_PROB = 0.6        # Whisper's own no-speech threshold

TRIGGER_DETECTOR = "trigger"    # wake_events.detector for the debug trigger route

# Why nothing hears the person, beside the error state (`problem` in the wake state). A code: the
# app has the words for it.
NO_MICROPHONE = "no_microphone"   # no input device, or it could not be opened
NO_SPEAKER = "no_speaker"         # no output device, or it could not be opened
NO_SOUND = "no_sound"             # the microphone is open and delivers nothing (off, not allowed)
QUIET_HOURS_REASON = "quiet_hours"
STOP_HINT = "thank you vox"

# How a reply ended, for its gate records (the store's flush_gate_records). The last two never
# reached a verdict; the ledger gives their outcome row a category of its own.
REPLY_COMPLETE = "complete"
REPLY_INTERRUPTED = "interrupted"
REPLY_CANCELLED = "cancelled"
REPLY_FAILED = "failed"

# Thinking lines (PL67, natural only): when a reply's speech has not started THINKING_AFTER_S
# after the turn closed, one short line from expression.THINKING is said first. Only for a
# reply the model writes; a scripted route (a lookup's announcement, a read-back, the clock)
# needs no model and says its own first line. Config: VOXSCRIBE_VOICE_THINKING_AFTER_S.
THINKING_AFTER_S = 1.5
# While armed, each model does a moment of work this often so that none has been unloaded or
# pushed out of memory when a person speaks. Config: VOXSCRIBE_VOICE_KEEP_WARM_S (0 = off).
KEEP_WARM_S = 60.0
THINKING_SOURCES = frozenset({"llm", "pre_stream"})

# Clause-streaming constants (T11) -- keep in sync with clause_splitter.CLAUSE_GAP_MAX_MS
_CLAUSE_GAP_MAX_MS = 300        # gap above this is perceptible; log a warning

# Phrases that end the conversation, including Whisper mishearings of "vox" (wox, wux, walks).
STOP_PHRASES: dict[str, set[str]] = {
    "hey vox": {
        "thank you vox", "thanks vox",
        "thank you wox", "thanks wox",
        "thank you wux", "thanks wux",
        "thank you walks", "thanks walks",
        "goodbye vox", "bye vox", "goodbye wox", "bye wox",
        "hey vox stop", "vox stop", "wox stop", "wux stop",
        "stop listening", "stop vox", "stop wox",
    },
}

# Words a final flush may add without changing the meaning; any other added word cancels the
# speculative reply (owner-decided 2026-10-17).
FUNCTION_WORDS = frozenset({
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "is", "it", "this", "that", "i", "you", "my",
    "your", "we", "me", "s", "ll", "d", "re", "ve", "m", "t",
})


# A person's own end phrase (SessionSettings.end_phrases) ends the session when it is most of
# the turn: the phrase's words in a row, and at most this many other words around them, so
# "okay goodbye" ends it and "I said goodbye to my sister" does not.
END_PHRASE_EXTRA_WORDS = 2


def _turn_is_own_end_phrase(words: list[str], phrase: str) -> bool:
    want = phrase.split()
    if not want or len(words) > len(want) + END_PHRASE_EXTRA_WORDS:
        return False
    return any(words[i:i + len(want)] == want for i in range(len(words) - len(want) + 1))


def is_stop_phrase(text: str, wake_phrase: str, end_phrases: tuple[str, ...] = ()) -> bool:
    """True when the turn ends the conversation: a built-in stop phrase anywhere in it, or one
    of the person's own end phrases as most of it. The person's phrases are added to the
    built-in ones, never put in their place."""
    norm = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    if any(p in norm for p in STOP_PHRASES.get(wake_phrase, set())):
        return True
    words = re.sub(r"[^\w\s']", " ", text.lower()).split()
    return any(_turn_is_own_end_phrase(words, p) for p in end_phrases)


# Plain ways a person closes a conversation (PL61), beside STOP_PHRASES and their own end
# phrases. A turn closes the session when, with CLOSING_FILLERS taken off either end, it is one of
# these, or when its last clause is one and the turn has at most CLOSING_MAX_WORDS words: "okay,
# thanks, that's all" and "great, bye" close it; "I said goodbye to my sister" does not.
CLOSING_PHRASES = frozenset({
    "that's all", "that is all", "that's all for now", "that'll be all", "that will be all",
    "that's it thanks", "that's it thank you", "okay i'm done", "i'm done", "i am done",
    "goodbye", "good bye", "bye", "bye bye", "bye for now", "stop", "never mind bye",
    "thanks bye", "thank you bye",
})
CLOSING_FILLERS = frozenset({"okay", "ok", "alright", "well", "so", "great", "cool", "perfect",
                             "thanks", "thank", "you", "much", "a", "lot", "vox", "then", "now",
                             "please", "oh", "um", "uh", "yeah", "for"})
CLOSING_MAX_WORDS = 8
# While the assistant is speaking these stop the speech and keep the session listening; while it
# listens, "stop" closes the session (CLOSING_PHRASES) and the rest are the HOLD control.
STOP_SPEAKING_PHRASES = frozenset({"stop", "wait", "hold on", "hang on", "stop talking",
                                   "wait a second", "wait a minute", "stop stop"})


def _closing_words(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text.lower().replace("’", "'").replace("-", " ")).split()


def _without_fillers(words: list[str]) -> list[list[str]]:
    """The words, and the words with fillers taken off the front, the back and both."""
    front = list(words)
    while front and front[0] in CLOSING_FILLERS:
        front.pop(0)
    back = list(words)
    while back and back[-1] in CLOSING_FILLERS:
        back.pop()
    both = list(front)
    while both and both[-1] in CLOSING_FILLERS:
        both.pop()
    return [words, front, back, both]


def _is_one_of(words: list[str], phrases: frozenset[str]) -> bool:
    return any(" ".join(w) in phrases for w in _without_fillers(words) if w)


def is_closing(text: str, wake_phrase: str, end_phrases: tuple[str, ...] = ()) -> bool:
    """True when the turn closes the conversation: a stop phrase (is_stop_phrase), or a plain
    closing as the whole short turn or its ending clause, never inside a longer sentence."""
    if is_stop_phrase(text, wake_phrase, end_phrases):
        return True
    words = _closing_words(text)
    if not words or len(words) > CLOSING_MAX_WORDS:
        return False
    if _is_one_of(words, CLOSING_PHRASES):
        return True
    clauses = [c for c in re.split(r"[,.!?;:]+", text) if c.strip()]
    return len(clauses) > 1 and _is_one_of(_closing_words(clauses[-1]), CLOSING_PHRASES)


def is_stop_speaking(text: str) -> bool:
    """"Stop", "wait" or "hold on" as the whole turn: said over the assistant, it stops the
    speech and the session keeps listening."""
    words = _closing_words(text)
    return 0 < len(words) <= 4 and _is_one_of(words, STOP_SPEAKING_PHRASES)


def spec_text_changed(pre: str, final: str) -> bool:
    """True when the final text is not the pre-flush text plus function words only."""
    pre_words = re.sub(r"[^\w\s]", " ", pre.lower()).split()
    final_words = re.sub(r"[^\w\s]", " ", final.lower()).split()
    if final_words[:len(pre_words)] != pre_words:
        return True
    return any(w not in FUNCTION_WORDS for w in final_words[len(pre_words):])


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w\s]", " ", text.lower()).split()


def partial_drift(previous: str, latest: str) -> float:
    """Word error of the latest partial against the previous one, over the previous one's words.

    Words the latest partial appends after them are new speech and do not count as drift."""
    ref = _words(previous)
    if not ref:
        return 0.0
    hyp = _words(latest)[:len(ref)]
    row = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        prev_diag, row[0] = row[0], i
        for j, h in enumerate(hyp, 1):
            prev_diag, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev_diag + (r != h))
    return row[-1] / len(ref)


# One-word answers that count as speech when the assistant has just asked a question (a
# read-back's "Shall I set it?"): a plain "yes" must not end the session.
SHORT_ANSWERS = frozenset({"yes", "yeah", "yep", "yup", "sure", "okay", "ok", "correct",
                           "right", "no", "nope", "nah"})


def is_genuine_speech(text: str, audio_duration_ms: int,
                      no_speech_prob: float | None = None, *,
                      short_answer: bool = False) -> bool:
    """False for a chime transcript, fewer than MIN_REPLY_WORDS words, under MIN_AUDIO_MS of
    unmuted audio, or a final decode Whisper itself scores as not speech. With `short_answer`
    (a question is waiting for its answer) one word of SHORT_ANSWERS is enough."""
    stripped = text.strip()
    if stripped.lower().rstrip(".!?,;:") in CHIME_TRANSCRIPTS:
        return False
    words = stripped.split()
    one_word_answer = (short_answer and len(words) == 1
                       and words[0].lower().strip(".!?,;:") in SHORT_ANSWERS)
    if len(words) < MIN_REPLY_WORDS and not one_word_answer:
        return False
    if audio_duration_ms < MIN_AUDIO_MS:
        return False
    if no_speech_prob is not None and no_speech_prob > MAX_NO_SPEECH_PROB:
        return False
    return True


class StablePartial:
    """The open utterance's last stable partial, the fallback when the final decode is late."""

    def __init__(self) -> None:
        self._previous = ""
        self.text = ""

    def update(self, partial: str) -> None:
        if not self._previous or partial_drift(self._previous, partial) <= DRIFT_GATE_THRESHOLD:
            self.text = partial
        self._previous = partial

    def clear(self) -> None:
        """A stable segment ended the utterance: its text is in the turn's stable texts now."""
        self._previous = self.text = ""


class WakeState(str, Enum):
    OFF = "off"
    ARMED = "armed"
    LISTENING = "listening"
    ERROR = "error"


class QuietHours:
    """Active during the configured window. start and end are 'HH:MM' strings.

    When start > end the window wraps midnight (e.g. 21:00-08:00).
    """

    def __init__(self, start: str, end: str) -> None:
        sh, sm = (int(x) for x in start.split(":"))
        eh, em = (int(x) for x in end.split(":"))
        self._start = datetime.time(sh, sm)
        self._end = datetime.time(eh, em)

    def active(self, now: datetime.datetime | None = None) -> bool:
        """Inside the window at `now` (its wall-clock time; the local clock when omitted)."""
        now = (now or datetime.datetime.now()).time().replace(second=0, microsecond=0)
        s, e = self._start, self._end
        if s <= e:
            return s <= now < e
        # wraps midnight
        return now >= s or now < e


_CONFIG_DEFAULT_WAKE_PHRASE = "hey vox"   # the Config dataclass default; used to detect explicit overrides


@dataclass(frozen=True)
class VoiceConfig:
    wake_phrase: str = "hey vox"
    trigger_phrase: str = ASR_CONFIRM_PHRASE    # what a person must say; shown in the UI
    detector: str = "openvocab"                 # display name until the detector is loaded
    quiet_hours: object | None = None           # anything with active() -> bool
    # When True, a wake inside the quiet-hours window is rejected and nothing plays.
    # Read from the core profile field quiet_hours_block_wake; the profile is the authority.
    quiet_hours_block_wake: bool = True
    max_turns: int = 0                          # 0 = no limit; from profile.reply.max_turns
    conv_idle_s: float = CONV_IDLE_S            # idle timeout per turn; from profile.reply.idle_timeout_s
    # End-of-turn silence from the profile; falls back to SILENCE_S when the profile is absent.
    end_of_turn_pause_s: float = SILENCE_S
    # How the assistant talks: "plain" (today's replies) or "natural" (voice/expression.py). The
    # default here is plain; from_profile and from_settings resolve the product mode's default.
    expressiveness: str = "plain"
    thinking_after_s: float = THINKING_AFTER_S
    no_speech_limit_s: float = NO_SPEECH_LIMIT_S
    keep_warm_s: float = KEEP_WARM_S

    @classmethod
    def from_settings(cls, settings) -> VoiceConfig:
        from app.local.voice.adapters.gate_policy import resolve_mode
        from app.local.voice.expression import resolve_expressiveness
        from app.local.voice.wake_setup import DEFAULT_DETECTOR, DETECTOR_ENV

        return cls(
            wake_phrase=getattr(settings, "wake_phrase", "hey vox").lower().strip(),
            detector=os.environ.get(DETECTOR_ENV, "").strip() or DEFAULT_DETECTOR,
            quiet_hours=getattr(settings, "quiet_hours", None),
            expressiveness=resolve_expressiveness(getattr(settings, "voice_expressiveness", None),
                                                  resolve_mode(None, settings)),
            thinking_after_s=float(getattr(settings, "voice_thinking_after_s", THINKING_AFTER_S)),
            keep_warm_s=float(getattr(settings, "voice_keep_warm_s", KEEP_WARM_S)),
            no_speech_limit_s=float(getattr(settings, "voice_no_speech_limit_s",
                                            NO_SPEECH_LIMIT_S)),
        )

    @classmethod
    def from_profile(cls, profile, settings=None) -> VoiceConfig:
        """Build from a voxscribe-core Profile; profile-driven fields replace defaults.

        When settings is supplied, explicitly configured server-config values win over
        the profile's defaults:
          - wake_phrase: settings.wake_phrase wins when it differs from the Config
            dataclass default (i.e. VOXSCRIBE_WAKE_PHRASE was set by the operator).
          - quiet_hours: settings.quiet_hours wins when settings.quiet_hours.enabled
            is True (i.e. VOXSCRIBE_QUIET_HOURS_ENABLED=true was set by the operator).
        Invariant: if the profile's quiet_hours_block_wake is False, no server setting
        may re-enable blocking. The profile field is the authority (VX-H5).
        The expressiveness is settings.voice_expressiveness when set, else the default of the
        product mode the gate runs under (gate_policy.resolve_mode).
        """
        from app.local.voice.adapters.gate_policy import resolve_mode
        from app.local.voice.expression import resolve_expressiveness
        from app.local.voice.wake_setup import DEFAULT_DETECTOR, DETECTOR_ENV

        # Wake-blocking policy comes from the profile field, not a mode-name check.
        quiet_hours_block_wake = getattr(profile, "quiet_hours_block_wake", True)

        quiet_hours: QuietHours | None = None
        if getattr(profile, "quiet_hours_enabled", False):
            quiet_hours = QuietHours(
                getattr(profile, "quiet_hours_start", "22:00"),
                getattr(profile, "quiet_hours_end", "07:00"),
            )

        wake = getattr(profile, "wake", None)
        wake_phrase = (getattr(wake, "phrase", "hey vox") if wake else "hey vox").lower().strip()

        reply = getattr(profile, "reply", None)
        max_turns = int(getattr(reply, "max_turns", 0)) if reply else 0
        conv_idle_s = float(getattr(reply, "idle_timeout_s", CONV_IDLE_S)) if reply else CONV_IDLE_S

        end_of_turn_pause_s = float(getattr(profile, "end_of_turn_pause_s", SILENCE_S))

        # Apply explicit server-config overrides on top of profile defaults.
        if settings is not None:
            # Wake phrase: explicit env override wins when it differs from the config default.
            settings_phrase = getattr(settings, "wake_phrase", _CONFIG_DEFAULT_WAKE_PHRASE)
            if settings_phrase and settings_phrase != _CONFIG_DEFAULT_WAKE_PHRASE:
                wake_phrase = settings_phrase.lower().strip()

            # Quiet hours: operator env override wins.
            cfg_qh = getattr(settings, "quiet_hours", None)
            if cfg_qh is not None and getattr(cfg_qh, "enabled", False):
                quiet_hours = QuietHours(
                    getattr(cfg_qh, "start", "22:00"),
                    getattr(cfg_qh, "end", "07:00"),
                )
                # Profile field is the authority: if it says no blocking, settings cannot override.
                if not getattr(profile, "quiet_hours_block_wake", True):
                    quiet_hours_block_wake = False

            # The pace of the conversation: an operator's value wins over the profile's.
            cfg_pause = getattr(settings, "end_of_turn_pause_s", None)
            if cfg_pause is not None:
                end_of_turn_pause_s = float(cfg_pause)

        return cls(
            wake_phrase=wake_phrase,
            detector=os.environ.get(DETECTOR_ENV, "").strip() or DEFAULT_DETECTOR,
            quiet_hours=quiet_hours,
            quiet_hours_block_wake=quiet_hours_block_wake,
            max_turns=max_turns,
            conv_idle_s=conv_idle_s,
            end_of_turn_pause_s=end_of_turn_pause_s,
            expressiveness=resolve_expressiveness(getattr(settings, "voice_expressiveness", None),
                                                  resolve_mode(profile, settings)),
            thinking_after_s=float(getattr(settings, "voice_thinking_after_s", THINKING_AFTER_S)),
            keep_warm_s=float(getattr(settings, "voice_keep_warm_s", KEEP_WARM_S)),
            no_speech_limit_s=float(getattr(settings, "voice_no_speech_limit_s",
                                            NO_SPEECH_LIMIT_S)),
        )


class StreamClock:
    """The Clock port, inline in the host: stream time is samples fed this turn."""

    def __init__(self, sample_rate: int = SAMPLE_RATE,
                 mono: Callable[[], int] | None = None) -> None:
        self._rate = sample_rate
        self._samples = 0
        self._mono = mono or (lambda: int(time.monotonic() * 1000))

    def reset(self) -> None:
        self._samples = 0

    def advance(self, samples: int) -> None:
        self._samples += int(samples)

    def stream_ms(self) -> int:
        return self._samples * 1000 // self._rate

    def mono_ms(self) -> int:
        return int(self._mono())


class _ClauseTalker:
    """Talker wrapper that logs a warning when the first audio of clause N+1 is not ready
    before clause N's expected playback end (a perceptible gap between clauses).

    The gap estimate is conservative: it compares the moment the next clause's first chunk
    exists against the moment the previous clause's first chunk existed plus the length of
    that clause's audio, treating a chunk as playing from the moment it is queued, which is
    the AudioOut contract.
    """

    def __init__(self, inner: Talker, clock: StreamClock) -> None:
        self._inner = inner
        self._clock = clock
        self._prev_pcm_duration_ms: int = 0
        self._prev_first_audio_ms: int | None = None
        self._clause_index: int = 0

    @property
    def sample_rate(self) -> int:
        return self._inner.sample_rate

    async def stream(self, text: str):
        self._clause_index += 1
        index = self._clause_index
        t_start = self._clock.mono_ms()
        first_ms: int | None = None
        samples = 0
        source = self._inner.stream(text)
        try:
            async for chunk in source:
                size = getattr(chunk, "size", len(chunk))
                if size and first_ms is None:
                    first_ms = self._clock.mono_ms()
                    # Gap = how much later this clause's audio is than the end of the last one.
                    if self._prev_first_audio_ms is not None and index > 1:
                        expected_prev_end = self._prev_first_audio_ms + self._prev_pcm_duration_ms
                        gap_ms = max(0, first_ms - expected_prev_end)
                        if gap_ms > 0:
                            log_tts.warning(
                                "tts: gap before clause %d dur_ms=%d synth_ms=%d (max=%d ms)",
                                index, gap_ms, first_ms - t_start, _CLAUSE_GAP_MAX_MS,
                            )
                samples += size
                yield chunk
        finally:
            # Record timing for the next clause's gap check, also for a clause cut short.
            if first_ms is not None:
                self._prev_first_audio_ms = first_ms
                self._prev_pcm_duration_ms = int(samples * 1000 / self._inner.sample_rate)
            aclose = getattr(source, "aclose", None)
            if aclose is not None:
                await aclose()

    async def synthesize(self, text: str) -> np.ndarray:
        return await self._inner.synthesize(text)

    async def fixed(self, phrase: str) -> np.ndarray:
        # Fixed phrases (cues, refusals) are not clauses; reset gap tracking.
        self._prev_first_audio_ms = None
        self._clause_index = 0
        return await self._inner.fixed(phrase)

    async def warm(self) -> None:
        await self._inner.warm()


class _FirstAudio:
    """The reply's speaker, marking when the reply's first audio is queued. Its lock lets a late
    thinking line be queued ahead of the reply's first clause, so one follows the other with no
    gap and no overlap (PL67). A clause counts as started when its first chunk exists, not when
    its synthesis begins: until then a thinking line may still be due."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.started = asyncio.Event()
        # The reply has its first clause of words. Its speech follows within the time one clause
        # takes to synthesize, so a thinking line is no longer wanted: it would play in front of
        # words that are ready and make the answer later.
        self.worded = asyncio.Event()
        self.lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        return getattr(self._inner, "available", True)

    async def play(self, pcm_float32_mono, sample_rate: int) -> None:
        async with self.lock:
            self.started.set()
            await self._inner.play(pcm_float32_mono, sample_rate)

    async def play_clause(self, clause, *, on_played=None) -> None:
        audio = clause.audio.__aiter__()
        try:
            first = await audio.__anext__()
        except StopAsyncIteration:
            return                               # no audio was made: nothing started
        async with self.lock:
            self.started.set()
            await self._inner.play_clause(replace(clause, audio=_then(first, audio)),
                                          on_played=on_played)

    async def play_file(self, path: str) -> None:
        await self._inner.play_file(path)

    def stop_playback(self) -> None:
        self._inner.stop_playback()

    @property
    def is_playing(self) -> bool:
        return self._inner.is_playing

    def playback_ref(self) -> np.ndarray:
        return self._inner.playback_ref()


async def _then(first, rest):
    """`first`, then everything `rest` still has."""
    yield first
    async for chunk in rest:
        yield chunk


async def _marking(sentences, event: asyncio.Event):
    """`sentences`, setting `event` when the first one arrives."""
    async for sentence in sentences:
        event.set()
        yield sentence


async def _only(sentence: str):
    yield sentence


async def _clause_sentence_stream(original_sentences):
    """Wrap an async sentence iterator to yield clauses instead of sentences.

    Each sentence from the delegate is split at valid clause boundaries so that
    the first clause can be synthesised and queued for playback before the rest
    of the sentence is ready. Gate and synthesis proceed per clause.
    """
    from app.local.voice.clause_splitter import split_into_clauses  # lazy: no model load

    async for sentence in original_sentences:
        for clause in split_into_clauses(sentence):
            yield clause


@dataclass
class VoicePorts:
    audio_in: AudioIn
    audio_out: AudioOut
    wake: WakeDetector
    recognizer: Recognizer
    talker: Talker
    delegate: Delegate
    speech: Speech
    gate: Gate
    store: SessionStore
    clock: StreamClock


def build_ports(app) -> VoicePorts:
    """The production adapters. Loads models: call off the event loop."""
    from app.local.voice.adapters import audio_portaudio
    from app.local.voice.adapters.asr_whisper import WhisperRecognizer
    from app.local.voice.adapters.delegate_ollama import OllamaDelegate
    from app.local.voice.adapters.gate_policy import CorePolicyGate, session_policy
    from app.local.voice.adapters.speech_heuristic import HeuristicSpeech
    from app.local.voice.adapters.store_postgres import PostgresSessionStore
    from app.local.voice.voice_provider import build_talker
    from app.local.voice.wake_setup import make_detector

    settings = getattr(app.state, "settings", None)
    engine = getattr(app.state, "audio_engine", None)
    profile_store = getattr(getattr(app, "state", None), "profile_store", None)

    def _voice_text(text: str, provider: str) -> str:
        # What the voice is given: numbers written out as words in every product and style;
        # the pronunciation entries of the spoken register only in natural (PL66).
        from app.local.voice.expression import NATURAL, voice_text

        session = current_session()
        return voice_text(text, provider,
                          natural=session is not None and session.expressiveness == NATURAL)

    def _get_voice_speed():
        # Prefer the session's row (read once at session open); fall back to store defaults.
        session = current_session()
        if session is not None:
            return (session.voice_id, session.speed)
        if profile_store is not None:
            asst = profile_store.get().assistant
            return (asst.voice_id, asst.speed)
        return ("", 1.0)

    recognizer = WhisperRecognizer(getattr(app.state, "providers", {}).get("asr"), settings)
    recognizer.warm()
    return VoicePorts(
        audio_in=audio_portaudio.PortAudioIn(engine),
        audio_out=audio_portaudio.PortAudioOut(engine),
        wake=make_detector(phrase=ASR_CONFIRM_PHRASE,
                           transcribe=getattr(recognizer, "confirm_words", None)),
        recognizer=recognizer,
        talker=build_talker(settings, get_voice_speed=_get_voice_speed, voice_text=_voice_text),
        delegate=OllamaDelegate(app),
        speech=HeuristicSpeech(),
        gate=CorePolicyGate(session_policy(app)),
        store=PostgresSessionStore(app),
        clock=StreamClock(mono=audio_portaudio.monotonic_ms),
    )


def make_wake_gate(ports: VoicePorts, phrase: str = ASR_CONFIRM_PHRASE) -> WakeGate:
    """The two-stage gate over the ports: WakeDetector, then Speech's voice check, then a
    Recognizer confirm pass."""
    # A detector that runs its own recognizer pass hands the gate that pass (one decode a wake).
    transcribe = getattr(ports.wake, "confirm", None) \
        or (lambda window: ports.recognizer.transcribe(window).words)
    return WakeGate(ports.wake, voice_ratio=ports.speech.voice_ratio, transcribe=transcribe,
                    config=GateConfig(phrase=phrase))


class PreRollQueue:
    """A session's audio source: audio already heard (after the wake phrase, or the start of an
    interjection that interrupted a reply), then live capture.

    `from_pre_roll` is True while the last chunk handed out was pre-roll: that audio predates
    the acknowledgement chime, so the chime's capture mute does not apply to it."""

    def __init__(self, pre_roll, live, chunk_frames: int = CHUNK_FRAMES) -> None:
        self._pre = deque(pre_roll[i: i + chunk_frames]
                          for i in range(0, len(pre_roll), chunk_frames))
        self._live = live
        self.from_pre_roll = False

    def pre_roll_pending(self) -> bool:
        """True while the next chunk is pre-roll: it predates any mute and is never muted."""
        return bool(self._pre)

    async def get(self):
        if self._pre:
            self.from_pre_roll = True
            return self._pre.popleft()
        self.from_pre_roll = False
        return await self._live.get()

    def get_nowait(self):
        if self._pre:
            self.from_pre_roll = True
            return self._pre.popleft()
        self.from_pre_roll = False
        return self._live.get_nowait()

    def empty(self) -> bool:
        return not self._pre and self._live.empty()


class RoomTone:
    """The room as it sounds when nobody speaks: the quietest recent capture, in the order it
    was heard. The turn detector settles on it before each turn, so it measures speech against
    the room and not against digital silence (end_of_turn.TurnDetector._settle, PL59).

    Fed with unmuted capture while armed and while listening; speech in it does not matter, the
    quietest chunks are the pauses. Until it has ROOM_TONE_CHUNKS it has no sample (a session
    started from the app with the listener off): the detector then settles on silence."""

    def __init__(self, history: int = ROOM_HISTORY_CHUNKS, size: int = ROOM_TONE_CHUNKS) -> None:
        self._recent: deque = deque(maxlen=max(history, size))
        self._size = size

    def offer(self, chunk) -> None:
        if len(chunk) != CHUNK_FRAMES:
            return
        pcm = np.asarray(chunk, dtype=np.float32).copy()
        self._recent.append((_rms(pcm), pcm))

    def sample(self) -> np.ndarray | None:
        if len(self._recent) < self._size:
            return None
        quiet = sorted(range(len(self._recent)), key=lambda i: self._recent[i][0])[:self._size]
        return np.concatenate([self._recent[i][1] for i in sorted(quiet)])


class TurnHearing:
    """What the recognizer has heard in the turn so far: whether any words, and when the last
    ones came (time.monotonic). Recognised words, not loudness, are what the turn's waits
    measure."""

    def __init__(self) -> None:
        self.last_mono: float | None = None
        self.marks = 0                  # how many times words came; the listener reads it

    @property
    def words(self) -> bool:
        return self.marks > 0

    def heard(self) -> None:
        self.last_mono = time.monotonic()
        self.marks += 1


class _TurnRing:
    """Capture held for the recognizer task: drop-oldest, closed with a None sentinel."""

    def __init__(self, capacity_chunks: int) -> None:
        self._q: asyncio.Queue = asyncio.Queue(maxsize=max(1, capacity_chunks) + 1)
        self._cap = max(1, capacity_chunks)
        self.pushed_samples = 0         # unmuted audio this turn, for the speech guard

    @property
    def pushed_ms(self) -> int:
        return self.pushed_samples * 1000 // SAMPLE_RATE

    def push(self, chunk) -> None:
        if self._q.qsize() >= self._cap:
            self._q.get_nowait()
        self._q.put_nowait(chunk)
        self.pushed_samples += len(chunk)

    def close(self) -> None:
        self._q.put_nowait(None)

    async def pop(self):
        return await self._q.get()


def _rms(chunk) -> float:
    return float((np.asarray(chunk, dtype=np.float32) ** 2).mean() ** 0.5)


def _take_queued(q) -> list:
    out = []
    while not q.empty():
        try:
            out.append(q.get_nowait())
        except asyncio.QueueEmpty:
            break
    return out


def _drain(q) -> None:
    _take_queued(q)


def _no_events(_kind: str, _data: dict) -> None:
    pass


class SessionTenantRequiredError(RuntimeError):
    """Tenant isolation is on and no tenant is bound: the host does not arm and opens no session.

    There is no fallback to a shared schema. A tenant is bound by a verified person (bind())."""

    code = "voice_tenant_unbound"


class DeviceUnavailable(RuntimeError):
    """AudioIn.start() could not open the audio device. `problem` is NO_MICROPHONE or NO_SPEAKER.

    Expected, not a crash: a desktop machine may have no microphone at all. The host says so in
    its state and looks again every DEVICE_RETRY_S, and asks no model for anything meanwhile."""

    def __init__(self, problem: str = NO_MICROPHONE) -> None:
        super().__init__(problem)
        self.problem = problem


class SessionInProgressError(RuntimeError):
    """The device cannot be bound to another tenant while a session is running."""

    code = "voice_session_in_progress"


@dataclass(frozen=True)
class SessionBinding:
    """Who and what a session is for. It comes from a verified credential, never from the audio:
    the request that arms the device host today, the connection's ticket for a network session.

    tenant        whose data the session reads and writes: the tenant key, the unit of isolation.
                  None only when tenant isolation is off (the single shared scope)
    product       the product the session serves (the loaded profile's mode)
    device        where the audio comes from
    organization  the verified `org` claim of whoever bound it, or None (a person on their own,
                  or isolation off)
    role          the verified `role` claim of whoever bound it, or None (isolation off)

    Organization and role are claims for access decisions (identity.py), never for choosing a
    schema: the tenant alone does that."""

    tenant: str | None = None
    product: str = ""
    device: str = ""
    organization: str | None = None
    role: str | None = None


@dataclass(frozen=True)
class SessionSettings:
    """What the person's saved assistant settings give one session, read once as it opens
    (SessionScope.prepare; the server's reads the tenant's row) and fixed for its length: a
    change saved meanwhile applies to the next session. Values arrive inside the product's
    limits (the server's profile_store.apply_product_clamp); this module only carries them.

    voice_id, speed   the synthesizer's voice and speed
    revision          the row's revision (0: no row); part of the stamped profile version
    assistant_name    what the assistant is called in the reply prompt
    persona_label     the role it is introduced as ("assistant", "companion"); an empty name
                      leaves the engine's own wording
    system_prompt     the owner's added instructions for the reply prompt, bounded; always
                      empty in senior care and classroom
    end_phrases       phrases that end the session in addition to STOP_PHRASES"""

    voice_id: str = ""
    speed: float = 1.0
    revision: int = 0
    assistant_name: str = ""
    persona_label: str = ""
    system_prompt: str = ""
    end_phrases: tuple[str, ...] = ()


@dataclass
class SessionContext:
    """One voice session: who it is for, the profile it runs under, and its state across turns.

    Opened by SessionScope.session(), which is the only place one is made. The binding and the
    profile version are fixed for the life of the session; a device bound to someone else
    meanwhile changes the next session, not this one."""

    session_id: str = ""            # set once the store has created the session row
    binding: SessionBinding = field(default_factory=SessionBinding)
    profile_version: str = ""       # the profile in force when the session opened
    voice_id: str = ""              # synthesizer voice: tenant's row, read once at session open
    speed: float = 1.0             # synthesizer speed: tenant's row, read once at session open
    settings: SessionSettings = field(default_factory=SessionSettings)   # the rest of the row
    history: list[dict] = field(default_factory=list)
    late_finals: list[asyncio.Task] = field(default_factory=list)   # final decodes past the window
    silent: bool = False            # turn 1 heard no genuine speech: leave no meeting behind
    barge_in: bool = False         # the user interrupted the previous reply
    played_text: str = ""          # what the user heard of it
    # After an interruption: what the assistant was saying (every clause handed to the speaker
    # and its thinking line) and the question it was answering, so a next turn that is only the
    # reply heard back is not taken for the person (barge_in.is_self_echo), and the question is
    # answered again, once.
    echo_text: str = ""
    echo_question: str = ""
    echo_retried: bool = False
    pre_roll: np.ndarray | None = None   # the interjection's start, captured during the reply
    seq: int = 0                   # sequence number of the last event the session published
    stop_requested: bool = False   # End from the app: the session closes at its next step
    muted_until: float | None = None    # Mute from the app: monotonic end of the hold, None unmuted
    # The silence before a turn, for a read-back's window (voice/reminder_dialog.py): when the
    # turn's capture was first unmuted (the last reply and its echo tail were over) and when
    # the person's speech began, in seconds on the ports' mono clock.
    reply_ended_mono: float | None = None
    speech_onset_mono: float | None = None
    # How the assistant talks in this session (VoiceConfig.expressiveness, fixed at open), and
    # what its last reply opened with and its last thinking line was (voice/expression.py names).
    expressiveness: str = "plain"
    last_opener: str | None = None
    last_thinking: str | None = None
    # The waits (PL61), in seconds of listening (capture read, not engine uptime): what is left
    # of the current wait (None: a fresh one at the next listen), the listening since the last
    # usable turn, and the last listen's length and what its wait had left after it.
    wait_left_s: float | None = None
    unused_s: float = 0.0
    listened_s: float = 0.0
    wait_after_s: float = 0.0
    listen_end: str = ""            # how the last listen ended: closed | idle | limit | gap | ...
    listen_heard: bool = False      # it heard words
    usable_turns: int = 0           # turns the engine used (answered, closed, a control)
    ignored: bool = False           # the last turn was not used: it takes no turn number
    held_captions: list = field(default_factory=list)   # captions held until a turn is usable
    stop_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def muted(self) -> bool:
        return self.muted_until is not None

    def request_stop(self) -> None:
        self.stop_requested = True
        self.muted_until = None
        self.stop_event.set()

    def next_seq(self) -> int:
        """The sequence number for the session's next event: 1, 2, 3, ... with no gap."""
        self.seq += 1
        return self.seq

    @property
    def tenant(self) -> str | None:
        return self.binding.tenant

    @property
    def product(self) -> str:
        return self.binding.product

    @property
    def device(self) -> str:
        return self.binding.device


_session: contextvars.ContextVar[SessionContext | None] = contextvars.ContextVar(
    "voxscribe_voice_session", default=None)


def current_session() -> SessionContext | None:
    """The voice session in scope, for adapters that write or publish on its behalf. None
    outside a session (the armed loop, a request, a test that calls an adapter directly)."""
    return _session.get()


class SessionScope:
    """Where the host enters a binding's scope and opens a session.

    This one is for a host with no tenant isolation: there is no tenant scope to enter, and a
    session is still an object in scope. The server's adapter (adapters/scope.py) adds the
    tenant's database scope, the refusal when isolation is on and no tenant is bound, and the
    profile version."""

    tenant_required = False         # True when a binding without a tenant must be refused

    def profile_version(self) -> str:
        """The profile in force for the tenant in scope. Read once, as a session opens."""
        return ""

    async def prepare(self, binding: SessionBinding) -> SessionSettings:
        """The binding's saved assistant settings, read once before its session opens. None
        saved here: the engine's defaults."""
        return SessionSettings()

    @contextmanager
    def bound(self, binding: SessionBinding) -> Iterator[None]:
        """Everything inside works for this binding's tenant, and so do the tasks it starts."""
        yield

    @contextmanager
    def session(self, binding: SessionBinding) -> Iterator[SessionContext]:
        """Open a session for this binding: its tenant's scope, with the session in scope."""
        with self.bound(binding):
            context = SessionContext(binding=binding, profile_version=self.profile_version())
            token = _session.set(context)
            try:
                yield context
            finally:
                _session.reset(token)


@dataclass
class ReplyResult:
    text: str                      # recorded as spoken: the heard text after an interruption
    interruption: Interruption | None = None
    pre_roll: np.ndarray | None = None


@dataclass(frozen=True)
class Initiated:
    """A line the device says without being asked: a reminder or timer that came due (PL46).
    `line` is said if the gate passes it; otherwise `neutral` (the due time only), if that
    passes; otherwise nothing. `tenant` is whose item it is: only their device says it."""

    item_id: str
    tenant: str | None
    line: str
    neutral: str | None = None


@dataclass(frozen=True)
class InitiatedResult:
    """What became of an initiated line. `owed`: not said now, to be said at the next session.

    reason  spoken | neutral (the gate refused the words; the time was said) | gate_refused
            (nothing passed) | tenant_not_bound | voice_not_ready | person_speaking | failed"""

    spoken: bool
    owed: bool
    reason: str
    text: str | None = None


class VoiceHost:
    """Builds the ports (once, off the loop), then runs armed, listening, armed, ...

    It also says lines nobody asked for (speak_initiated, PL46): a reminder or timer that came
    due. Gate first, with a ledger of its own; the chime and the line through AudioOut, which
    mutes capture for its own audio; never while the room has a voice in it, and it stops at
    once when someone starts speaking. With a session open the line waits for the end of the
    turn's reply and is said before the device listens again."""

    def __init__(self, config: VoiceConfig, ports: VoicePorts | None = None, *,
                 build: Callable[[], VoicePorts] | None = None,
                 wake_gate: WakeGate | None = None,
                 publish: Callable[[str, dict], None] | None = None,
                 scope: SessionScope | None = None,
                 binding: SessionBinding | None = None) -> None:
        if ports is None and build is None:
            raise ValueError("VoiceHost needs ports or a build function")
        self.config = config
        self.ports = ports
        self._build = build
        self._gate = wake_gate
        self._publish = publish or _no_events
        self._scope = scope or SessionScope()
        self._binding = binding or SessionBinding()    # who the device's sessions are for
        self._served: SessionBinding | None = None      # the binding the adapters last worked for
        self._open: SessionContext | None = None        # the device's session, while one runs
        self._claimed = False                           # a session took its binding: starting or running
        self._stop_pending = False                      # End arrived while a session was still opening
        self._rebound = False                           # bind() changed it: the armed loop re-enters
        self._task: asyncio.Task | None = None
        self._cues: set[asyncio.Task] = set()      # cues playing off the hot path
        self._capture_reset_pending = False
        self._initiated: list[tuple[Initiated, asyncio.Future]] = []   # waiting for a turn's end
        self._initiated_lock = asyncio.Lock()
        self._last_voice_mono: float | None = None   # armed: when capture last held a voice
        self._room = RoomTone()                        # what the room sounds like (PL59)
        self._last_farewell: str | None = None         # the device's last farewell (PL61)
        self._session_listeners: list[Callable[[str | None], None]] = []
        self.initiated_hold_s = INITIATED_HOLD_S
        self._state: dict = {
            "state": WakeState.OFF,
            "model": config.detector,      # replaced by the detector's model_name once loaded
            "phrase": config.wake_phrase,
            "trigger": config.trigger_phrase,
            "meeting_id": None,            # set for the duration of a session
            "problem": None,               # why nothing hears the person (NO_MICROPHONE, ...)
        }
        self._armed_at_start = True        # False: off until arm(), whoever it is bound to
        self._device_missing = False       # the last AudioIn.start() found no device

    @classmethod
    def from_app(cls, app) -> VoiceHost:
        from app.local.voice.adapters.events_app import publish as publish_event
        from app.local.voice.adapters.scope import TenantSessionScope

        profile = getattr(getattr(app, "state", None), "profile", None)
        settings = getattr(getattr(app, "state", None), "settings", None)
        if profile is not None:
            config = VoiceConfig.from_profile(profile, settings=settings)
        else:
            config = VoiceConfig.from_settings(settings)
        # The device starts with no tenant. With isolation on it stays off until a verified
        # person binds it (routers/wake.py); with isolation off there is no tenant to wait for.
        scope = TenantSessionScope(app)
        return cls(config, build=lambda: build_ports(app), publish=publish_event,
                   scope=scope, binding=scope.device_binding())

    # ------------------------------------------------------------------ state

    @property
    def state(self) -> WakeState:
        return self._state["state"]

    def snapshot(self) -> dict:
        """The device's state. `problem` is in it only while there is one."""
        return {k: v for k, v in self._state.items() if k != "problem" or v is not None}

    def set_state(self, s: WakeState) -> None:
        self._state["state"] = s

    @property
    def binding(self) -> SessionBinding:
        return self._binding

    @property
    def bound(self) -> bool:
        """False when tenant isolation is on and nobody has bound the device yet."""
        return self._binding.tenant is not None or not self._scope.tenant_required

    def bind(self, binding: SessionBinding) -> bool:
        """Say who the device's sessions are for. True when the binding changed.

        The armed loop leaves the old scope on its next frame and comes back in the new one. A
        session in progress keeps the binding it opened with, so binding the device to another
        tenant while one runs is refused, from the moment the session takes its binding (it may
        still be starting). A binding with no tenant unbinds: with isolation on the host then
        goes off until it is bound again.

        When the tenant changes, the previous one is told the device is off for them, in their
        own scope and before the swap: from here on the room's speech is someone else's."""
        if binding == self._binding:
            return False
        if binding.tenant != self._binding.tenant and (self._claimed or self._open is not None):
            raise SessionInProgressError("a voice session is in progress for another tenant")
        if binding.tenant != self._binding.tenant and self.state != WakeState.OFF:
            self._publish_device("wake_state", self.snapshot() | {"state": WakeState.OFF.value,
                                                                  "meeting_id": None})
        self._binding = binding
        self._rebound = True
        log.info("voice host: bound tenant=%s product=%s device=%s", binding.tenant,
                 binding.product, binding.device)
        return True

    def _device_binding(self) -> SessionBinding:
        """The binding the device works for now, or SessionTenantRequiredError. When it is no
        longer the tenant the adapters last worked for, what they hold for that person goes."""
        binding = self._binding
        if not self.bound:
            raise SessionTenantRequiredError(
                "tenant isolation is on and no tenant is bound to the voice host")
        served, self._served = self._served, binding
        if served is not None and served.tenant != binding.tenant:
            self._forget(served)
        return binding

    def _forget(self, served: SessionBinding) -> None:
        """Drop what the adapters hold in memory for the person the device served before (the
        delegate's open tasks and waiting results), inside that person's scope so the rows this
        updates are theirs. An adapter with nothing to forget has no forget()."""
        forget = getattr(getattr(self.ports, "delegate", None), "forget", None)
        if forget is None:
            return
        with self._scope.bound(served):
            forget()
        log.info("voice host: dropped the state held for tenant=%s", served.tenant)

    def arm(self) -> bool:
        if self.state in (WakeState.ARMED, WakeState.LISTENING):
            return False
        if not self.bound:
            raise SessionTenantRequiredError(
                "tenant isolation is on and no tenant is bound to the voice host")
        self.set_state(self._resting_state())
        self._publish_device("wake_state", self.snapshot())
        return True

    def _resting_state(self) -> WakeState:
        """What the listener is between sessions: armed only while something hears the person."""
        return WakeState.ERROR if self._state["problem"] else WakeState.ARMED

    def _set_problem(self, problem: str | None) -> None:
        """Record why nothing hears the person, or None when something does again, and say so once.
        A session in progress keeps its state: it ends by itself when no audio arrives."""
        if self._state["problem"] == problem:
            return
        self._state["problem"] = problem
        if problem:
            log.warning("voice host: nothing hears the person, problem=%s", problem)
        else:
            log.info("voice host: the microphone hears again")
        if self.state in (WakeState.ARMED, WakeState.ERROR):
            self.set_state(self._resting_state())
            self._publish_state(self.state)

    def disarm(self) -> bool:
        if self.state == WakeState.OFF:
            return False
        self.set_state(WakeState.OFF)
        self._publish_device("wake_state", self.snapshot())
        return True

    @property
    def ready(self) -> bool:
        return self.ports is not None

    def _publish_state(self, state: WakeState) -> None:
        self._publish_device("wake_state", self.snapshot() | {"state": state.value})

    def _publish_device(self, kind: str, data: dict) -> None:
        """Publish an event about the device rather than a session (wake_state, capture_health).

        The device works for one tenant at a time, so its events go to that tenant: they are
        published in the binding's scope, whichever scope the caller is in (a request to arm or
        disarm, the capture watchdog, the host's own loop). With a tenant required and nobody
        bound there is nobody to tell, and nothing is published. A device event is no session's,
        even when published from inside one, so it never takes a session's sequence number."""
        if not self.bound:
            return
        token = _session.set(None)
        try:
            with self._scope.bound(self._binding):
                self._publish(kind, data)
        finally:
            _session.reset(token)

    @staticmethod
    async def _closing_cue(p: VoicePorts) -> None:
        """The sound of a session ending on its own. Never raises."""
        try:
            await p.audio_out.play_file(CHIME_CLOSED)
        except Exception:
            log.debug("voice host: closing cue failed (non-critical)")

    async def _touch_models(self, p: VoicePorts, *, recognizer: bool = True) -> None:
        """A moment of work for each model, so it is loaded and in memory. Never raises.

        The reply model's server unloads a model it has not used for a while, and the system
        pushes idle memory out when other programs want it. Either turns the next reply into
        seconds of waiting, and those seconds used to end in a time limit: words not recognised,
        or a clause the voice gave up on."""
        self._touched_at = time.monotonic()
        jobs = [p.delegate.warm()]
        touch = getattr(p.recognizer, "touch", None)
        if recognizer and touch is not None:
            jobs.append(asyncio.get_running_loop().run_in_executor(None, touch))
        voice = getattr(p.talker, "touch", None)
        if voice is not None:
            jobs.append(voice())
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, Exception):
                log.debug("voice host: a model could not be kept warm: %s",
                          type(result).__name__)

    def _touch_is_stale(self) -> bool:
        """True when the models were last touched longer ago than the keep-warm interval (or
        never, or keeping warm is off): only then is a touch at the wake phrase worth its cost."""
        touched = getattr(self, "_touched_at", None)
        every = self.config.keep_warm_s
        return touched is None or every <= 0 or time.monotonic() - touched > every

    async def _stay_warm(self, p: VoicePorts) -> None:
        """While armed, touch the models every keep_warm_s. A session keeps its own busy."""
        every = self.config.keep_warm_s
        if every <= 0:
            return
        while True:
            await asyncio.sleep(every)
            if self.state == WakeState.ARMED:
                await self._touch_models(p)

    def _play_cue(self, path: str) -> asyncio.Task:
        """Play a cue as a background task. The AudioOut adapter mutes capture for the cue and
        its decay (EchoGuard.notify_chime), so nothing waits for it to finish."""
        task = asyncio.create_task(self.ports.audio_out.play_file(path), name="voice-cue")
        self._cues.add(task)
        task.add_done_callback(self._cues.discard)
        return task

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> asyncio.Task:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run(), name="voice-host")
        return self._task

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def run(self) -> None:
        """Outer wrapper: any unhandled exception resets to armed after CRASH_RESET_S, and after
        longer each time it fails again. A missing microphone is not one (DeviceUnavailable)."""
        log.info("voice host: starting")
        crashes = 0
        if self.bound and self._armed_at_start:
            self.set_state(WakeState.ARMED)
        elif not self.bound:
            log.info("voice host: off until a tenant is bound (tenant isolation is on)")
        try:
            while True:
                if self.state == WakeState.OFF:
                    await asyncio.sleep(ARMED_POLL_S)
                    continue
                began = time.monotonic()
                try:
                    await self._armed_session_loop()
                except asyncio.CancelledError:
                    raise
                except DeviceUnavailable as exc:
                    self._device_missing = True
                    self._set_problem(exc.problem)
                    await asyncio.sleep(DEVICE_RETRY_S)
                except SessionTenantRequiredError as exc:
                    log.warning("voice host: not arming: %s", exc)
                    self.set_state(WakeState.OFF)
                    self._publish_device("wake_state", self.snapshot())
                except Exception:
                    crashes = 1 if time.monotonic() - began >= CRASH_FORGET_S else crashes + 1
                    wait_s = min(CRASH_RESET_S * 2 ** (crashes - 1), CRASH_RESET_MAX_S)
                    log.exception("voice host: crashed -- resetting in %.0f s", wait_s)
                    self.set_state(WakeState.ERROR)
                    self._publish_state(WakeState.ERROR)
                    await asyncio.sleep(wait_s)
                    if self.state == WakeState.ERROR:
                        self.set_state(WakeState.ARMED)
        except asyncio.CancelledError:
            log.info("voice host: stopped (cancelled)")
            self.set_state(WakeState.OFF)
            raise

    async def _ready(self) -> VoicePorts:
        if self.ports is None:
            log.info("voice host: loading adapters detector=%s", self.config.detector)
            self.ports = await asyncio.to_thread(self._build)
        return self.ports

    async def _wake_gate(self) -> WakeGate:
        p = await self._ready()
        if self._gate is None:
            self._gate = make_wake_gate(p, self.config.trigger_phrase)
            log.info("voice host: wake gate ready detector=%s", p.wake.model_name)
        return self._gate

    async def _armed_session_loop(self) -> None:
        p = await self._ready()
        gate = await self._wake_gate()
        self._state["model"] = gate.detector.model_name
        # Armed means armed for someone: wake candidates are that person's rows, so the whole
        # armed stretch runs in the binding's scope, and with no tenant bound it does not start.
        binding = self._device_binding()
        self._rebound = False
        with self._scope.bound(binding):
            # The microphone first: armed is said, and a model asked for anything, only once
            # something can hear the person. Raises DeviceUnavailable when nothing can.
            await p.audio_in.start()
            if self._device_missing:
                self._device_missing = False
                self._set_problem(None)
            if self.state == WakeState.OFF:         # disarmed while the device opened
                await p.audio_in.stop()
                return
            self.set_state(self._resting_state())
            log.info("[Vox Initialized] armed detector=%s patience=%d threshold=%.2f; say %r to "
                     "start", gate.detector.model_name, gate.detector.patience_frames,
                     gate.config.threshold, self.config.trigger_phrase)
            self._publish_state(self.state)

            # Resident models before the first wake: the reply model and the talker.
            asyncio.create_task(p.delegate.warm(), name="delegate-warm")
            asyncio.create_task(p.talker.warm(), name="talker-warm")
            asyncio.create_task(self._warm_lines(p), name="lines-warm")

            audio_q = p.audio_in.subscribe()
            warmer = asyncio.create_task(self._stay_warm(p), name="stay-warm")
            try:
                await self._armed(p, gate, audio_q)
            finally:
                warmer.cancel()
                p.audio_in.unsubscribe(audio_q)
                await p.audio_in.stop()

    # ------------------------------------------------------------------ capture + wake

    async def _armed(self, p: VoicePorts, gate: WakeGate, audio_q) -> None:
        """Stages capture and recognize while armed: 80 ms frames through the wake gate.

        Every candidate is recorded with its score and reject reason; a rejected one plays no
        sound and opens no session.
        """
        frame_buf = np.zeros(0, dtype=np.float32)
        out = p.audio_out
        while True:
            if self.state == WakeState.OFF:
                log.info("voice host: disarmed -- closing mic")
                return
            if self._rebound:
                log.info("voice host: binding changed -- leaving the previous scope")
                return

            try:
                chunk = await asyncio.wait_for(audio_q.get(), timeout=QUEUE_POLL_S)
            except asyncio.TimeoutError:
                continue            # capture delivers nothing: a disarm must still be seen
            if self._capture_reset_pending:
                self._capture_reset_pending = False
                gate.reset()
                frame_buf = np.zeros(0, dtype=np.float32)
            rms = _rms(chunk)

            # Barge-in: energy over the playback estimate stops playback.
            if out.is_playing and rms > RMS_FLOOR:
                ref = out.playback_ref()
                if ref.size:
                    pb_rms = _rms(ref)
                    if rms > BARGE_RATIO * max(pb_rms, MIN_PLAYBACK_RMS):
                        log.info("voice host: barge-in mic_rms=%.4f pb_rms=%.4f", rms, pb_rms)
                        out.stop_playback()
            # No wake detection while the speaker plays: it would hear itself.
            if out.is_playing:
                continue
            if not p.audio_in.capture_muted():
                self._room.offer(chunk)
                if rms > RMS_FLOOR * IDLE_SPEECH_RMS_FACTOR:
                    self._last_voice_mono = p.clock.mono_ms() / 1000   # someone is talking

            frame_buf = np.concatenate([frame_buf, np.asarray(chunk, dtype=np.float32)])
            while frame_buf.shape[0] >= FRAME_SAMPLES:
                frame, frame_buf = frame_buf[:FRAME_SAMPLES], frame_buf[FRAME_SAMPLES:]
                # Off the loop: a candidate frame includes the voice check and the confirm pass.
                decision = await asyncio.to_thread(gate.process, frame)

                tele = gate.pop_telemetry()
                if tele is not None:
                    log.info("wake: peak_score=%.3f frames=%d peak_rms=%.4f",
                             tele.peak_score, tele.frames, tele.peak_rms)
                if decision is None:
                    continue

                ratio = ("n/a" if decision.speech_ratio is None
                         else f"{decision.speech_ratio:.2f}")
                if not decision.accepted:
                    log.info("wake: candidate rejected detector=%s score=%.3f reason=%s "
                             "speech_ratio=%s", decision.detector, decision.score,
                             decision.reject_reason, ratio)
                    await p.store.record_wake(score=decision.score, accepted=False,
                                              reject_reason=decision.reject_reason,
                                              detector=decision.detector,
                                              speech_ratio=decision.speech_ratio)
                    continue

                # Quiet hours: reject the wake when the window is active AND this mode
                # blocks wakes during quiet hours.  Senior care never blocks a wake
                # (quiet_hours_block_wake=False for that mode; VX-H5).
                quiet = self.config.quiet_hours
                if (quiet is not None and quiet.active()
                        and self.config.quiet_hours_block_wake):
                    log.info("wake: rejected (quiet hours) score=%.3f", decision.score)
                    await p.store.record_wake(score=decision.score, accepted=False,
                                              reject_reason=QUIET_HOURS_REASON,
                                              detector=decision.detector,
                                              speech_ratio=decision.speech_ratio)
                    frame_buf = np.zeros(0, dtype=np.float32)
                    gate.reset()    # or the same phrase scores again on the next frames
                    continue

                if self.state == WakeState.LISTENING:
                    log.info("voice host: already listening -- wake ignored")
                    continue

                log.info("wake-word-listener: DETECTED detector=%s score=%.3f speech_ratio=%s",
                         decision.detector, decision.score, ratio)

                # Keep "hey vox, how are you" in one breath: the audio after the phrase, what is
                # left in the frame buffer and what queued during the confirm all predate the
                # chime and go to the session as pre-roll. The chime then fires without being
                # awaited; capture is muted for it and its decay (the adapter pre-arms the echo
                # guard), so the session drops what the mic hears of it.
                pre_roll = np.concatenate([decision.pre_roll, frame_buf,
                                           *_take_queued(audio_q)])
                frame_buf = np.zeros(0, dtype=np.float32)
                self._play_cue(CHIME_ACK)
                # The person now talks for a second or two: the reply model and the voice use
                # it to come back if they were unloaded. The recognizer is about to be used.
                # Not when they were touched a moment ago: that work would only compete with
                # recognising the first request (it did, in the room session of 2026-12-26).
                if self._touch_is_stale():
                    self._wake_warm = asyncio.create_task(
                        self._touch_models(p, recognizer=False), name="wake-warm")

                self._publish_state(WakeState.LISTENING)
                try:
                    await self.run_session(PreRollQueue(pre_roll, audio_q),
                                           score=decision.score, detector=decision.detector,
                                           speech_ratio=decision.speech_ratio)
                except Exception:
                    log.exception("voice host: session failed")
                    await out.play_file(CHIME_ERR)
                finally:
                    self.set_state(self._resting_state())
                    self._publish_state(self.state)
                    log.info("[Vox Stopped] back to armed; say %r to start a new conversation",
                             self.config.trigger_phrase)
                    _drain(audio_q)
                    frame_buf = np.zeros(0, dtype=np.float32)
                    gate.reset()    # detector state and held audio predate the session

    # ------------------------------------------------------------------ session

    async def run_session(self, audio_q, *, score: float, detector: str = TRIGGER_DETECTOR,
                          speech_ratio: float | None = None,
                          binding: SessionBinding | None = None) -> None:
        """One conversation, inside its session's scope: every store write and event below
        happens for the session's tenant, and the tasks it starts inherit that.

        `binding` is who the session is for; without one it is the device's (bind()). With
        tenant isolation on and no tenant, this raises SessionTenantRequiredError and nothing
        is written."""
        if binding is None:
            binding = self._device_binding()
        # The device is taken from this line, with no await since the binding was read: bind()
        # refuses another tenant until the session has ended. prepare() below is a round trip,
        # and an arm that landed in it used to be told the device was theirs while this
        # conversation was written for the tenant before them.
        self._claimed = True
        try:
            # Load the tenant's assistant profile once before the session scope is entered.
            # prepare() may query the database; it is not on the audio path.
            prepared = await self._scope.prepare(binding)
            with self._scope.session(binding) as session:
                session.settings = prepared
                session.voice_id = prepared.voice_id
                session.speed = prepared.speed
                session.expressiveness = self.config.expressiveness
                log.info("voice host: session open tenant=%s product=%s device=%s profile=%s "
                         "expressiveness=%s", session.tenant, session.product, session.device,
                         session.profile_version, session.expressiveness)
                self._open = session
                if self._stop_pending:
                    session.request_stop()
                self._session_opened(session)
                # The reply model reads this session's instructions while the person is still
                # saying their first request, so the first reply reads only their words.
                if self.ports is not None:
                    warm = asyncio.create_task(self.ports.delegate.warm(), name="voice-warm")
                    warm.add_done_callback(lambda t: t.cancelled() or t.exception())
                try:
                    await self._conversation(audio_q, session, score=score, detector=detector,
                                             speech_ratio=speech_ratio)
                finally:
                    self._open = None
        finally:
            self._claimed = False
            self._stop_pending = False
            # Lines still waiting for a turn's end are said with no session open instead.
            waiting, self._initiated = self._initiated, []
            for _u, fut in waiting:
                if not fut.done():
                    fut.set_result(None)

    async def _conversation(self, audio_q, session: SessionContext, *, score: float,
                            detector: str, speech_ratio: float | None) -> None:
        """Many turns until a closing, End, the idle wait or the no-speech limit (PL61).

        A turn the engine cannot use (no words, one word, noise) is ignored: it takes no turn
        number and the wait goes on as it was. Silent close (T03): a session that never had a
        usable turn is deleted (the wake_events row is kept for audit with its link cleared);
        its captions were never published (_publish_segment), so nothing shown goes with it."""
        p = await self._ready()
        self.set_state(WakeState.LISTENING)
        try:
            p.speech.reset()
            use_turns = True
            log.info("voice host: using the turn detector")
        except RuntimeError:
            use_turns = False
            log.info("voice host: turn detector unavailable, falling back to silence counter")

        session_id = await p.store.create_session(score, detector=detector,
                                                   speech_ratio=speech_ratio)
        session.session_id = session_id
        self._state["meeting_id"] = session_id
        log.info("[Vox Initialized] meeting_id=%s", session_id)

        turn_n = 0
        # T15: per-session pacing, length and level state.
        from app.local.voice.controls import ControlState   # lazy: boundary test
        from app.local.voice.memory import MemoryStore      # lazy: boundary test
        control_state = ControlState()
        # T15: last reply text, for the REPEAT intent.  Stored as a one-element list so
        # _handle_control() can read it without an extra method parameter.
        last_reply: list[str] = [""]
        # T19: in-session fact store, cleared at session close.
        memory = MemoryStore()
        max_turns = self.config.max_turns  # 0 means no limit
        try:
            while True:
                turn_n += 1
                if max_turns > 0 and turn_n > max_turns:
                    log.info("voice host: max turns reached limit=%d session=%s",
                             max_turns, session_id)
                    break
                if not await self._turn(p, audio_q, session_id, turn_n, use_turns, session,
                                        control_state, last_reply, memory):
                    break
                if session.ignored:
                    session.ignored = False
                    turn_n -= 1                 # an unused turn takes no turn number
            # Ended by a closing, End, a wait or the limit: a session that never had a usable
            # turn leaves nothing behind. (One cancelled under it is closed as it stands.)
            session.silent = session.usable_turns == 0
        finally:
            session.held_captions.clear()
            self._state["meeting_id"] = None
            await self._await_late_finals(session)
            # A read-back still waiting for its yes is declined: nothing is set by silence.
            closed = getattr(p.delegate, "session_closed", None)
            if closed is not None:
                try:
                    await closed(session_id)
                except Exception:
                    log.exception("voice host: delegate session close failed meeting_id=%s",
                                  session_id)
            if session.silent:
                log.info("wake: silent close -- no usable speech in the session meeting_id=%s",
                         session_id)
                # discard_session extends the SessionStore port in this server; a store
                # without it closes the session normally.
                discard = getattr(p.store, "discard_session", p.store.close_session)
                await discard(session_id)
            else:
                await p.store.close_session(session_id)
                log.info("voice host: session closed meeting_id=%s turns=%d",
                         session_id, turn_n)

    async def _turn(self, p: VoicePorts, audio_q, session_id: str, turn_n: int,
                    use_turns: bool, session: SessionContext,
                    control_state=None, last_reply: list[str] | None = None,
                    memory=None) -> bool:
        """One turn: listen, recognise, reply. False when the conversation is over."""
        history = session.history
        stream = p.recognizer.open_stream(session_id)
        ring = _TurnRing(int(TURN_RING_S * SAMPLE_RATE / CHUNK_FRAMES))
        texts: list[str] = []
        partial = StablePartial()
        hearing = TurnHearing()
        recognize = asyncio.create_task(
            self._recognize(p, ring, stream, session_id, turn_n, texts, partial, use_turns,
                            hearing),
            name="voice-recognize")

        # After a barge-in the interjection has already started: its first audio was captured
        # while the reply played, and opens this turn.
        listen_q = audio_q
        if session.pre_roll is not None and session.pre_roll.size:
            listen_q = PreRollQueue(session.pre_roll, audio_q)
        session.pre_roll = None
        session.speech_onset_mono = session.reply_ended_mono = None

        if await self._listen(p, listen_q, ring, turn_n, use_turns, session, hearing):
            heard = bool(texts) or bool(partial.text)
            if session.stop_requested:
                log.info("[Vox Stopped] ended from the app (turn=%d)", turn_n)
                ring.close()
                recognize.cancel()
                return False
            if session.listen_end == "limit":
                log.info("[Vox Stopped] no usable speech for %.0f s of listening (turn=%d)",
                         self.config.no_speech_limit_s, turn_n)
                ring.close()
                recognize.cancel()
                await self._closing_cue(p)
                return False
            if heard:
                # The wait ran out after the person said something (by then it is the
                # conversation's wait from their last words, PL59): answer what they said.
                # Closing in silence here deleted conversations in which the person had spoken.
                log.info("wake: turn %d closed at the %s wait with words heard", turn_n,
                         "first-turn" if turn_n == 1 else "idle")
            else:
                if turn_n > 1:
                    log.info("[Vox Stopped] idle timeout after %d turn(s)", turn_n - 1)
                else:
                    log.info("[Vox Stopped] first-turn audio timeout")
                ring.close()
                recognize.cancel()
                await self._closing_cue(p)
                return False

        turn_end_ms = p.clock.mono_ms()

        # Start the reply model on the text recognised so far, so generation overlaps the
        # final decode; kept only if the decode adds function words (spec_text_changed).
        # Not after a barge-in: the speculative stream has no system prompt to carry the
        # interruption note.
        prefetch = " ".join(texts).strip()
        speculation = None
        if (not session.barge_in and len(prefetch.split()) >= SPEC_MIN_WORDS
                and not is_closing(prefetch, self.config.wake_phrase,
                                   session.settings.end_phrases)):
            speculation = p.delegate.speculate(prefetch, history or None)
            log.info("voice host: speculative reply started words=%d", len(prefetch.split()))

        # Fast finalize (T10): the end cue plays off the hot path and the final decode starts
        # at once on the audio buffered at close. It gets FINALIZE_TIMEOUT_MS; past that the
        # stable partial stands in, and the decode keeps running and is stored when it lands.
        self._play_cue(CHIME_END)
        final = asyncio.create_task(
            self._finalize(p, ring, recognize, stream, session_id, turn_n, texts),
            name="voice-finalize")
        try:
            no_speech_prob = await asyncio.wait_for(asyncio.shield(final),
                                                    timeout=FINALIZE_TIMEOUT_MS / 1000)
            turn_text = " ".join(texts).strip()
            source = "final"
        except asyncio.TimeoutError:
            no_speech_prob = None
            turn_text = " ".join([*texts, partial.text]).strip()
            source = "partial"
            if not turn_text:
                # No partial stands in: the words are still being recognised. Wait for them.
                try:
                    no_speech_prob = await asyncio.wait_for(
                        asyncio.shield(final), timeout=FINALIZE_NO_PARTIAL_MS / 1000)
                    turn_text = " ".join(texts).strip()
                    source = "final-late"
                except asyncio.TimeoutError:
                    source = "none"
            if source != "final-late":
                session.late_finals.append(final)
        asr_final_ms = p.clock.mono_ms()
        log.info("voice host: asr final +%d ms from turn end source=%s turn=%d",
                 asr_final_ms - turn_end_ms, source, turn_n)

        def cancel_speculation() -> None:
            if speculation is not None:
                speculation.cancel()

        if session.stop_requested:
            log.info("[Vox Stopped] ended from the app (turn=%d)", turn_n)
            cancel_speculation()
            return False
        if not turn_text:
            # No words: a cough, a door, the room. Never the end of a session (PL61).
            log.info("[Vox Listening] the turn held no words (turn=%d); listening on", turn_n)
            cancel_speculation()
            return self._ignore_turn(session)
        if session.barge_in and is_self_echo(turn_text, session.echo_text):
            # The interruption was the reply's own sound, and this turn is the reply heard back.
            # Checked before the stop and closing phrases: an echoed "thanks" ends nothing.
            cancel_speculation()
            speculation = None
            question = session.echo_question
            session.barge_in, session.played_text, session.echo_text = False, "", ""
            if not question or session.echo_retried:
                log.info("[Vox Listening] heard its own reply (turn=%d); listening on", turn_n)
                return self._ignore_turn(session)
            log.info("[Vox Thinking] heard its own reply (turn=%d); answering the question "
                     "again", turn_n)
            session.echo_retried = True
            if history and history[-1] == {"role": "user", "content": question}:
                history.pop()                   # the unanswered question goes in once
            turn_text = question
        if session.barge_in and is_stop_speaking(turn_text):
            # "Stop" said over the assistant: the speech stopped when it was interrupted, and
            # the session goes on listening.
            log.info("[Vox Listening] stop while speaking (turn=%d); listening on", turn_n)
            cancel_speculation()
            self._use_turn(session)
            session.barge_in, session.played_text = False, ""
            session.ignored = True              # no reply: the next words keep this number
            return True
        if is_closing(turn_text, self.config.wake_phrase, session.settings.end_phrases):
            log.info("[Vox Stopped] stop phrase detected (turn=%d)", turn_n)
            cancel_speculation()
            self._use_turn(session)
            await self._farewell(p, session, session_id, turn_n, turn_text, history=history,
                                 turn_end_ms=turn_end_ms, asr_final_ms=asr_final_ms,
                                 audio_q=audio_q)
            return False
        # Speech guard (T03): chime echoes, sub-threshold audio, one-word transcripts and
        # decodes Whisper scores as not speech get no reply, and end nothing (PL61).
        awaiting = getattr(p.delegate, "awaiting_answer", None)
        short_answer = bool(awaiting is not None and awaiting(session_id))
        if not is_genuine_speech(turn_text, ring.pushed_ms, no_speech_prob,
                                 short_answer=short_answer):
            log.info("wake: speech guard blocked turn=%d words=%d audio_ms=%d no_speech=%s; "
                     "listening on", turn_n, len(turn_text.split()), ring.pushed_ms,
                     "n/a" if no_speech_prob is None else f"{no_speech_prob:.2f}")
            cancel_speculation()
            return self._ignore_turn(session)
        self._use_turn(session)
        if speculation is not None:
            if spec_text_changed(prefetch, turn_text):
                log.info("voice host: speculation cancelled, content drift")
                speculation.cancel()
                speculation = None
            else:
                log.info("voice host: speculation accepted, no content drift")

        # T15: check for a spoken control intent before routing to the LLM.
        from app.local.voice.controls import ControlIntent  # lazy
        intent = self._control_intent(turn_text)
        if intent != ControlIntent.NONE:
            if speculation is not None:
                speculation.cancel()
            log.info("voice host: control intent=%s turn=%d", intent.value, turn_n)
            return await self._handle_control(
                p, intent, control_state, last_reply or [""])

        # The reply generates and plays while the barge-in watcher reads capture; an
        # interruption ends both, and its audio opens the next turn.
        self._publish("wake.reply", {"meetingId": session_id, "turn": turn_n,
                                     "phase": "thinking", "userText": turn_text, "text": ""})
        note = interruption_note(session.played_text) if session.barge_in else None
        thinking_before = session.last_thinking
        result = await self._reply(session_id, turn_n, turn_text, history=history or None,
                                   speculation=speculation, turn_end_ms=turn_end_ms,
                                   asr_final_ms=asr_final_ms, audio_q=audio_q, note=note,
                                   control_state=control_state, memory=memory)
        interrupted = result.interruption is not None
        self._publish("wake.reply", {"meetingId": session_id, "turn": turn_n,
                                     "phase": "done", "userText": turn_text,
                                     "text": result.text, "interrupted": interrupted})
        history.append({"role": "user", "content": turn_text})
        if result.text:
            history.append({"role": "assistant", "content": result.text})
        session.barge_in = interrupted
        session.played_text = result.text if interrupted else ""
        if interrupted:
            said = [result.interruption.full_text]
            if session.last_thinking is not None and session.last_thinking != thinking_before:
                from app.local.voice.expression import THINKING  # lazy: boundary test
                said.insert(0, THINKING.get(session.last_thinking, ""))
            session.echo_text = " ".join(t for t in said if t)
            session.echo_question = turn_text
        else:
            session.echo_text, session.echo_question, session.echo_retried = "", "", False
        if interrupted:
            session.pre_roll = result.pre_roll
        else:
            # A reminder or timer that came due during the turn is said now, after the reply
            # and before the device listens again (PL46).
            pre = await self._speak_queued(p, audio_q, session)
            if pre is not None:
                session.pre_roll = pre
            else:
                _drain(audio_q)
        if result.text and last_reply is not None:
            last_reply[0] = result.text
        if session.stop_requested:
            log.info("[Vox Stopped] ended from the app during the reply (turn=%d)", turn_n)
            return False
        return True

    def _use_turn(self, session: SessionContext) -> None:
        """The turn is the engine's to use: its captions are shown, the no-speech count starts
        again, and the next listen has a fresh wait."""
        session.usable_turns += 1
        session.unused_s = 0.0
        session.wait_left_s = None
        held, session.held_captions = session.held_captions, []
        for payload in held:
            self._publish("wake.transcript", payload)

    @staticmethod
    def _ignore_turn(session: SessionContext) -> bool:
        """A turn the engine cannot use: ignored. The wait goes on from where it was (its time
        listening counts, the words in it extend nothing), the no-speech count goes on, and while
        the session has no usable turn its captions are never shown. Returns True: listen on."""
        session.ignored = True
        session.wait_left_s = session.wait_after_s
        session.unused_s = session.listened_s + (0.0 if session.listen_heard
                                                 else session.unused_s)
        if session.usable_turns == 0:
            session.held_captions.clear()
        return True

    async def _farewell(self, p: VoicePorts, session: SessionContext, session_id: str,
                        turn_n: int, turn_text: str, *, history, turn_end_ms: int,
                        asr_final_ms: int | None, audio_q) -> None:
        """A closing phrase: one short farewell, through the gate like a reply, then the session
        closes (PL61). Natural: from expression.FAREWELLS, never the device's last one. Plain:
        expression.PLAIN_FAREWELL. Neither End from the app nor an idle end says anything."""
        from app.local.voice.expression import NATURAL, farewells, pick  # lazy: boundary test

        options = farewells(session.expressiveness)
        name = pick(options, self._last_farewell if session.expressiveness == NATURAL else None)
        if name is None:
            return
        stream = ReplyStream(sentences=_only(options[name]), source="farewell")
        self._publish("wake.reply", {"meetingId": session_id, "turn": turn_n,
                                     "phase": "thinking", "userText": turn_text, "text": ""})
        result = await self._reply(session_id, turn_n, turn_text, history=history or None,
                                   turn_end_ms=turn_end_ms, asr_final_ms=asr_final_ms,
                                   audio_q=audio_q, scripted=stream)
        self._publish("wake.reply", {"meetingId": session_id, "turn": turn_n,
                                     "phase": "done", "userText": turn_text,
                                     "text": result.text,
                                     "interrupted": result.interruption is not None})
        if result.text == options[name]:
            self._last_farewell = name
        log.info("voice host: farewell=%s spoken=%s turn=%d", name,
                 result.text == options[name], turn_n)

    def _control_intent(self, turn_text: str):
        """The spoken control this turn is, handled here with no model, or ControlIntent.NONE."""
        from app.local.voice.controls import detect_control  # lazy
        return detect_control(turn_text)

    async def _handle_control(self, p: VoicePorts, intent, control_state, last_reply: list[str]) -> bool:
        """Execute a spoken control intent. Returns True (keep session open) always."""
        from app.local.voice.controls import ACK_CUE, ControlIntent  # lazy
        if intent == ControlIntent.HOLD:
            try:
                await p.audio_out.play_file(CHIME_END)
            except Exception:
                log.debug("voice host: hold cue failed (non-critical)")
            return True

        if intent == ControlIntent.REPEAT:
            if last_reply[0]:
                try:
                    pcm = await p.talker.synthesize(last_reply[0])
                    await p.audio_out.play(pcm, p.talker.sample_rate)
                except Exception:
                    log.exception("voice host: repeat synthesis failed")
            else:
                try:
                    await p.audio_out.play_file(CHIME_ACK)
                except Exception:
                    log.debug("voice host: repeat chime failed (non-critical)")
            return True

        if control_state is not None:
            # Speed controls do nothing when the active voice has one pace; speak a notice
            # through the same synthesis path as other control replies (synthesize -> play).
            if intent in (ControlIntent.SLOWER, ControlIntent.FASTER):
                if getattr(p.talker, "speed_fixed", False):
                    from app.local.voice.controls import FIXED_PACE_CUE
                    try:
                        pcm = await p.talker.synthesize(FIXED_PACE_CUE)
                        await p.audio_out.play(pcm, p.talker.sample_rate)
                    except Exception:
                        log.debug("voice host: fixed-pace notice failed (non-critical)")
                    return True
            if intent == ControlIntent.SLOWER:
                control_state.apply_slower()
            elif intent == ControlIntent.FASTER:
                control_state.apply_faster()
            elif intent == ControlIntent.SHORTER:
                control_state.apply_shorter()
            elif intent == ControlIntent.LONGER:
                control_state.apply_longer()
            elif intent == ControlIntent.VOLUME_UP:
                control_state.apply_volume_up()
            elif intent == ControlIntent.VOLUME_DOWN:
                control_state.apply_volume_down()
            log.info("voice host: control applied speed=%.2f volume=%.2f suffix=%r",
                     control_state.speed, control_state.volume, control_state.prompt_suffix)
        try:
            pcm = await p.talker.synthesize(ACK_CUE)
            await p.audio_out.play(pcm, p.talker.sample_rate)
        except Exception:
            log.debug("voice host: control ack failed (non-critical)")
        return True

    async def _finalize(self, p: VoicePorts, ring: _TurnRing, recognize: asyncio.Task, stream,
                        session_id: str, turn_n: int, texts: list[str]) -> float | None:
        """Drain the recognizer task, then the final decode of what it still buffers. Stores
        and appends the final segments; returns the decode's no_speech_prob when known."""
        ring.close()
        try:
            await asyncio.wait_for(recognize, timeout=RECOGNIZE_DRAIN_TIMEOUT_S)
        except asyncio.TimeoutError:
            recognize.cancel()
            log.warning("voice host: recognizer drain timeout turn=%d", turn_n)
        if stream is None:
            return None
        try:
            for seg in await asyncio.to_thread(stream.flush):
                await self._segment(p, session_id, turn_n, seg, texts)
        except Exception:
            log.warning("voice host: final decode failed turn=%d", turn_n)
            return None
        return getattr(stream, "no_speech_prob", None)

    async def _await_late_finals(self, session: SessionContext) -> None:
        """Final decodes that passed the finalize window land before the session closes."""
        if not session.late_finals:
            return
        done, pending = await asyncio.wait(session.late_finals,
                                           timeout=RECOGNIZE_DRAIN_TIMEOUT_S)
        for task in pending:
            task.cancel()
        log.info("voice host: late final decodes stored=%d dropped=%d meeting_id=%s",
                 len(done), len(pending), session.session_id)

    async def _listen(self, p: VoicePorts, audio_q, ring: _TurnRing, turn_n: int,
                      use_turns: bool, session: SessionContext | None = None,
                      hearing: TurnHearing | None = None) -> bool:
        """Stage turn: feed capture to the recognizer and the turn policy until the turn ends.

        Returns True when the turn timed out (no audio, or idle past the deadline) or the session
        was ended from the app. While the session is muted capture is read and dropped: nothing
        reaches the recognizer or the turn policy, and the deadline is the end of the mute hold.

        The waits are measured in listening: capture read after the turn opened, 32 ms a chunk,
        so they mean the same in a replay as on the device (PL61). The first turn's wait
        (FIRST_TURN_WAIT_S) is for a person to begin; a later turn's is conv_idle_s. Only
        recognised speech extends one: once `hearing` has words the wait is conv_idle_s after
        the last of them, so a person who is talking is never cut off and the turn ends on
        their pause (PL59). Loudness extends nothing. A wait carried over from an ignored turn
        (session.wait_left_s) goes on from where it was. Past no_speech_limit_s of listening
        with no recognised speech the session ends, however loud the room. Afterwards the
        session says how long this listen was, what the wait had left and why it ended."""
        pause_s = self.config.end_of_turn_pause_s
        silence_needed = int(pause_s * SAMPLE_RATE / CHUNK_FRAMES)
        cap_chunks = int(CAP_S * SAMPLE_RATE / CHUNK_FRAMES)
        conv_idle_s = self.config.conv_idle_s
        if session is not None and session.wait_left_s is not None:
            wait_s = session.wait_left_s
        else:
            wait_s = max(pause_s + FIRST_TURN_GRACE_S, FIRST_TURN_WAIT_S) if turn_n == 1 \
                else conv_idle_s
        unused_s = session.unused_s if session is not None else 0.0
        limit_s = self.config.no_speech_limit_s
        listened = 0.0
        heard_marks = hearing.marks if hearing is not None else 0
        heard_at: float | None = None
        if use_turns:
            set_pause = getattr(p.speech, "set_pause", None)
            if set_pause is not None:
                set_pause(pause_s)      # the product's pace: patient for a companion, brisk for an assistant
            set_room = getattr(p.speech, "set_room", None)
            if set_room is not None:
                set_room(self._room.sample())   # measure speech against this room, not silence
            p.speech.reset()
        p.clock.reset()
        silence_run = 0
        chunks = 0
        clock_error_logged = False
        pre_roll_pending = getattr(audio_q, "pre_roll_pending", lambda: False)
        log.info("[Vox Listening] turn=%d (say your question, or %r to stop)", turn_n, STOP_HINT)
        was_muted = False

        def ended(reason: str) -> bool:
            if session is not None:
                session.listen_end = reason
                session.wait_after_s = max(0.0, wait_s - listened)
                session.listen_heard = heard_at is not None
                session.listened_s = listened - heard_at if heard_at is not None else listened
            return reason != "closed"

        try:
            while True:
                if session is not None and session.stop_requested:
                    return ended("stop")
                muted = session is not None and session.muted
                if was_muted and not muted:         # unmuted: a fresh wait for the person to speak
                    wait_s = listened + conv_idle_s
                was_muted = muted
                if hearing is not None and hearing.marks != heard_marks:
                    heard_marks, heard_at = hearing.marks, listened
                if muted:
                    remaining = session.muted_until - time.monotonic()
                    if remaining <= 0:
                        return ended("idle")
                    timeout = min(remaining, QUEUE_POLL_S)
                else:
                    idle_end = wait_s if heard_at is None else max(wait_s, heard_at + conv_idle_s)
                    if listened >= idle_end:
                        return ended("idle")
                    unheard = unused_s + listened if heard_at is None else listened - heard_at
                    if unheard >= limit_s:
                        return ended("limit")
                    timeout = QUEUE_POLL_S
                from_pre_roll = pre_roll_pending()
                try:
                    chunk = await asyncio.wait_for(audio_q.get(), timeout=timeout)
                except asyncio.TimeoutError:
                    if session is not None and session.muted:
                        continue                    # a capture gap while muted ends nothing
                    return ended("gap")
                if session is not None and (session.muted or session.stop_requested):
                    continue                        # Mute (as of this chunk): not recognised, not a turn
                if not from_pre_roll:
                    listened += len(chunk) / SAMPLE_RATE

                rms = _rms(chunk)

                # Echo guard: our own playback, cues and their tails never reach the recognizer.
                # Pre-roll predates the acknowledgement chime and is never muted.
                if not from_pre_roll and p.audio_in.capture_muted():
                    silence_run = 0
                    continue
                self._room.offer(chunk)

                if session is not None:
                    now_s = p.clock.mono_ms() / 1000
                    if session.reply_ended_mono is None:
                        session.reply_ended_mono = now_s
                    if (session.speech_onset_mono is None
                            and rms > RMS_FLOOR * IDLE_SPEECH_RMS_FACTOR):
                        session.speech_onset_mono = now_s
                ring.push(chunk)
                chunks += 1

                if use_turns:
                    p.clock.advance(len(chunk))
                    decisions: list[TurnDecision] = p.speech.process(chunk)
                    if chunks % TICK_EVERY_FRAMES == 0:
                        try:
                            decisions = p.speech.tick(p.clock.stream_ms()) or decisions
                        except ClockDomainError:
                            if not clock_error_logged:
                                log.error("voice host: turn clock is not stream time; pause "
                                          "decision skipped turn=%d", turn_n, exc_info=True)
                                clock_error_logged = True
                    d = decisions[-1] if decisions else None
                    if d is not None and d.closes_turn:
                        log.info("wake: turn %d closed action=%s silence_ms=%d",
                                 turn_n, d.action, d.silence_ms)
                        return ended("closed")
                else:
                    silence_run = silence_run + 1 if rms < RMS_FLOOR else 0
                    if silence_run >= silence_needed:
                        log.info("wake: turn %d end-of-silence chunks=%d", turn_n, chunks)
                        return ended("closed")

                if chunks >= cap_chunks:
                    log.info("wake: turn %d hard cap chunks=%d", turn_n, chunks)
                    return ended("closed")
        except Exception:
            log.exception("voice host: audio collection error turn=%d", turn_n)
            return ended("error")

    async def _recognize(self, p: VoicePorts, ring: _TurnRing, stream, session_id: str,
                         turn_n: int, texts: list[str], partial: StablePartial,
                         use_turns: bool, hearing: TurnHearing | None = None) -> None:
        """Stage recognize during a turn: stable segments are stored and fed to the policy;
        partials are published and tracked for the fast-finalize fallback."""
        while True:
            chunk = await ring.pop()
            if chunk is None:
                return
            if stream is None:
                continue
            try:
                stable = await asyncio.to_thread(stream.push, chunk)
                for seg in stable:
                    self._publish_segment(session_id, turn_n, seg)
                if stable:
                    partial.clear()
                for seg in stream.pop_partials():
                    self._publish_segment(session_id, turn_n, seg)
                    if seg.text:
                        partial.update(seg.text)
                        if hearing is not None:
                            hearing.heard()
                        if use_turns:
                            # Whether the sentence is finished is judged on what has been heard
                            # so far, not only on what the recognizer has settled.
                            try:
                                p.speech.update_text(" ".join([*texts, partial.text]).strip())
                            except Exception:
                                pass
                for seg in stable:
                    await p.store.add_segment(session_id, seg)
                    if seg.text:
                        texts.append(seg.text)
                        if hearing is not None:
                            hearing.heard()
                        if use_turns:
                            try:
                                p.speech.update_text(" ".join(texts))
                            except Exception:
                                pass
            except Exception:
                log.exception("voice host: transcription error")

    async def _segment(self, p: VoicePorts, session_id: str, turn_n: int,
                       seg: TranscriptSegment, texts: list[str]) -> None:
        self._publish_segment(session_id, turn_n, seg)
        await p.store.add_segment(session_id, seg)
        if seg.text:
            texts.append(seg.text)

    def _publish_segment(self, session_id: str, turn_n: int, seg: TranscriptSegment) -> None:
        """A caption. Until the session has a usable turn its captions are held and shown only
        when the turn is used (_use_turn): a session that keeps nothing never showed anything
        (PL61). Once one turn is used, captions are live again."""
        if not seg.text:
            return
        payload = {
            "meetingId": session_id, "turn": turn_n,
            "segment": {"id": seg.id, "text": seg.text, "state": seg.state,
                        "startMs": seg.start_ms, "endMs": seg.end_ms},
        }
        session = current_session()
        if (session is not None and session.session_id == session_id
                and session.usable_turns == 0):
            session.held_captions.append(payload)
            return
        self._publish("wake.transcript", payload)

    # ------------------------------------------------------------------ reply + playback

    async def reply_turn(self, session_id: str, turn_n: int, text: str, *,
                         history: list[dict] | None = None, speculation=None,
                         turn_end_ms: int = 0, asr_final_ms: int | None = None,
                         control_state=None, memory=None) -> str:
        """Stages reply and playback for one turn, without the barge-in watch. Returns the text
        recorded as spoken."""
        result = await self._reply(session_id, turn_n, text, history=history,
                                   speculation=speculation, turn_end_ms=turn_end_ms,
                                   asr_final_ms=asr_final_ms,
                                   control_state=control_state, memory=memory)
        return result.text

    def _barge_in_enabled(self, p: VoicePorts) -> bool:
        # Capture energy is the user's voice only when the speaker is cancelled out of it.
        return bool(getattr(p.audio_in, "echo_cancelled", False))

    async def _reply(self, session_id: str, turn_n: int, text: str, *,
                     history: list[dict] | None = None, speculation=None,
                     turn_end_ms: int = 0, asr_final_ms: int | None = None,
                     audio_q=None, note: str | None = None,
                     control_state=None, memory=None,
                     scripted: ReplyStream | None = None) -> ReplyResult:
        """Stages reply, playback and barge-in for one turn.

        Sentences are split into clauses (T11) so synthesis of clause N+1 starts while N plays.
        With `audio_q` (and an echo-cancelled capture) barge-in is watched during playback.
        `note` appended to the system prompt (barge-in); `control_state`/`memory` build prefix (T15/T19).
        `scripted` is a reply the host wrote (the farewell, PL61): it stands in for the delegate's
        and passes the gate and the records like any reply.

        Gate records (5a): the turn's evaluations are journalled in memory while it is spoken
        and handed to the store's ledger once the verdict is known, before the reply row and
        its event; the `finally` does it for a reply that never got there (cancelled, failed),
        so what was spoken always has its decisions and an outcome that says how it ended.
        """
        p = await self._ready()
        turn = None                                  # the store's record, once the turn is open
        verdict: tuple[str, str] | None = None       # (decision, category) the host acted on
        ended = REPLY_FAILED
        try:
            log.info("[Vox Thinking] turn=%d words=%d history_turns=%d barge_in=%s", turn_n,
                     len(text.split()), len(history) // 2 if history else 0, note is not None)

            # T19: extract facts from this turn, then build the [Memory] block.
            system_prefix: str | None = None
            if memory is not None:
                from app.local.voice.memory import memory_block  # lazy: boundary test
                memory.extract(text, turn_n)
                mems = memory.retrieve()
                if mems:
                    system_prefix = memory_block(mems)
                    log.info("voice host: memory block facts=%d turn=%d", len(mems), turn_n)

            # T15: append the prompt suffix from spoken length controls.
            if control_state is not None and control_state.prompt_suffix:
                suffix = control_state.prompt_suffix
                system_prefix = f"{system_prefix}\n\n{suffix}" if system_prefix else suffix

            turn = await p.store.begin_turn(session_id, turn_n, text)
            # PL09: every gate evaluation in this reply is journalled for the gate records, and
            # a gate that raises or answers late fails the reply closed.
            from app.local.voice.adapters.gate_policy import TurnGate  # lazy: boundary test
            turn_gate = TurnGate.for_turn(p.gate, turn)
            extra: dict = {}
            if note:
                extra["system_note"] = note
            if system_prefix:
                extra["system_prefix"] = system_prefix
            if turn_gate.faulted:
                # What was heard could not be put on record and this policy does not speak
                # without that (5a). No model is asked and nothing is delegated. The stage is
                # handed the gate's own line as its only candidate; the faulted gate refuses it
                # like anything else, and the stage's refusal speaks the scripted fallback.
                if speculation is not None:
                    speculation.cancel()
                stream = ReplyStream(sentences=_only(turn_gate.fail_closed_phrase),
                                     source="gate_fault")
            elif scripted is not None:
                if speculation is not None:
                    speculation.cancel()
                stream = scripted
            else:
                stream = await p.delegate.reply(text, session_id, turn_id=turn.turn_id,
                                                history=history, speculation=speculation,
                                                **extra)

            # T11: split into clauses so synthesis of clause N+1 starts while N plays.
            clause_stream = ReplyStream(
                sentences=_clause_sentence_stream(stream.sentences),
                source=stream.source,
                cue=turn_gate.scripted(stream.cue),          # scripted lines pass the gate too
                lead_in=turn_gate.scripted(stream.lead_in),
                fallback="",        # recorded below, and only once the gate has seen it
            )
            clause_talker = _ClauseTalker(p.talker, p.clock)

            # T13: wrap with HeardReply so an interruption records only played clauses.
            # Each clause handed to the speaker tells the app the reply is being spoken, with
            # the words handed over so far: "thinking" before it and "done" after it stand.
            def speaking(spoken: str) -> None:
                self._publish("wake.reply", {"meetingId": session_id, "turn": turn_n,
                                             "phase": "speaking", "userText": text,
                                             "text": spoken})

            heard = HeardReply(p.clock, on_speaking=speaking)
            speaker = _FirstAudio(p.audio_out) if p.audio_out is not None else None
            if speaker is not None:
                clause_stream.sentences = _marking(clause_stream.sentences, speaker.worded)
            sentences = heard.sentences(clause_stream.sentences)
            clause_stream.sentences = sentences
            # The record is outermost: a clause is released the moment the stage hands it
            # over, and announced when its first audio is pulled towards the speaker.
            speak = asyncio.create_task(speak_reply(
                clause_stream, gate=heard.gate(turn_gate), talker=clause_talker,
                audio_out=heard.audio_out(speaker), clock=p.clock, user_text=text,
                # G7 reads this turn's receipts, not the session's tool rows (PL43).
                session_tools=turn_gate.tools(
                    lambda: p.store.turn_receipts(session_id, turn.turn_id))),
                name="voice-reply")

            thinking = self._think_if_late(p, turn_gate, speaker, stream.source, text,
                                           turn_end_ms, turn_n)
            pre_roll = None
            try:
                if audio_q is not None and self._barge_in_enabled(p):
                    pre_roll = await self._watch_barge_in(p, audio_q, speak)
                else:
                    pre_roll = await self._until_ended(p, speak)
                completed = await self._settle(speak, interrupted=pre_roll is not None)
            finally:
                if not speak.done():
                    speak.cancel()
                if thinking is not None and not thinking.done():
                    thinking.cancel()
            ended = current_session()
            if pre_roll is not None and ended is not None and ended.stop_requested:
                p.audio_out.stop_playback()         # a clause queued while the stage was cancelled

            interruption = None
            if pre_roll is not None:
                await sentences.aclose()
                if speculation is not None:
                    speculation.cancel()
                interruption = heard.interruption()
                outcome = heard.outcome(completed, end_ms=p.clock.mono_ms())
                log.info("[Vox Interrupted] turn=%d heard=%d of %d clause(s)", turn_n,
                         len(heard.played_clauses), len(heard.released))
            else:
                outcome = completed
            if interruption is None and outcome.decision == GATE_PASS and not outcome.sentences:
                # The source yielded nothing. The stream's fallback line would become the reply
                # text (the reply event, the stored reply, the history, the repeat phrase), so
                # it passes the gate like the other scripted lines and is recorded as the
                # no-reply line, not as a reply that passed.
                outcome.text, outcome.decision, outcome.category = turn_gate.fallback(
                    stream.fallback)
            if outcome.first_audio_ms is not None:
                log.info("voice host: first audio +%d ms from turn end",
                         outcome.first_audio_ms - turn_end_ms)
            verdict = (outcome.decision, outcome.category)
            ended = REPLY_INTERRUPTED if interruption is not None else REPLY_COMPLETE
            await self._flush_gate_records(p, turn, verdict, ended)
            extra_turn = {"interruption": interruption} if interruption is not None else {}
            await p.store.add_turn(turn, outcome, turn_end_ms=turn_end_ms,
                                   asr_final_ms=asr_final_ms, **extra_turn)
            log.info("[Vox Ready] turn=%d reply %s decision=%s", turn_n,
                     "interrupted" if interruption else "complete", outcome.decision)
            return ReplyResult(text=outcome.text, interruption=interruption,
                               pre_roll=pre_roll)
        except asyncio.CancelledError:
            if verdict is None:
                ended = REPLY_CANCELLED
            raise
        except Exception:
            log.exception("voice host: reply failed meeting_id=%s", session_id)
            return ReplyResult(text="")
        finally:
            if turn is not None:
                await self._flush_gate_records(p, turn, verdict, ended)

    def _think_if_late(self, p: VoicePorts, turn_gate, speaker: _FirstAudio | None,
                       source: str, text: str, turn_end_ms: int,
                       turn_n: int) -> asyncio.Task | None:
        """In natural, a task that says one thinking line if the reply's speech has not started
        THINKING_AFTER_S after the turn closed (PL67). None when no line can be due: plain, a
        scripted route, a turn that was only a yes, a no or a correction, a faulted gate."""
        from app.local.voice.expression import NATURAL, is_brief_answer  # lazy: boundary test

        session = current_session()
        if (speaker is None or session is None or session.expressiveness != NATURAL
                or source not in THINKING_SOURCES or is_brief_answer(text)
                or turn_gate.faulted):
            return None
        return asyncio.create_task(
            self._thinking_line(p, session, turn_gate, speaker, turn_end_ms, turn_n),
            name="voice-thinking")

    async def _thinking_line(self, p: VoicePorts, session: SessionContext, turn_gate,
                             speaker: _FirstAudio, turn_end_ms: int, turn_n: int) -> None:
        from app.local.voice.expression import THINKING, pick  # lazy: boundary test

        due_s = self.config.thinking_after_s - (p.clock.mono_ms() - turn_end_ms) / 1000
        try:
            await asyncio.wait_for(speaker.worded.wait(), timeout=max(0.0, due_s))
            return                       # the reply has its words in time: nothing to say
        except asyncio.TimeoutError:
            pass
        name = pick(THINKING, session.last_thinking)
        if name is None:
            return
        pcm = await self._line_pcm(p, THINKING[name])
        if pcm is None or not getattr(pcm, "size", len(pcm)):
            return
        async with speaker.lock:
            if speaker.started.is_set() or speaker.worded.is_set():
                return                               # the reply got there while it loaded
            if turn_gate.scripted(THINKING[name]) is None:
                log.info("voice host: thinking=%s refused by the gate turn=%d", name, turn_n)
                return
            await p.audio_out.play(pcm, p.talker.sample_rate)
        session.last_thinking = name
        log.info("voice host: thinking=%s turn=%d at +%d ms from turn end", name, turn_n,
                 p.clock.mono_ms() - turn_end_ms)

    @staticmethod
    async def _line_pcm(p: VoicePorts, text: str):
        """A fixed line the assistant says on its own, pre-rendered in the reply voice when the
        talker can (its `line`), else the talker's fixed-phrase cache. None on failure."""
        try:
            line = getattr(p.talker, "line", None)
            return await (line(text) if line is not None else p.talker.fixed(text))
        except Exception:
            log.exception("voice host: a fixed line could not be rendered")
            return None

    async def _warm_lines(self, p: VoicePorts) -> None:
        """Pre-render fixed lines and known fixed phrases in the talker's voice, off the hot
        path and before the first turn, so a cache hit during a turn costs nothing.

        For a Caramel talker this waits for the engine to finish loading before rendering, so
        the lines come from Caramel rather than the fallback. A failed or cancelled load is
        handled silently; lines then come from Kokoro on demand.
        """
        # This starts at the same moment as the talker's own warm-up, so a talker that loads
        # (wait_ready) is waited for; True means its own voice renders the phrases below.
        wait_ready = getattr(p.talker, "wait_ready", None)
        own_voice = bool(await wait_ready()) if wait_ready is not None else False

        from app.local.voice.expression import NATURAL, THINKING, farewells  # lazy

        # Pre-render thinking lines and farewells when the talker supports line().
        if self.config.expressiveness == NATURAL and getattr(p.talker, "line", None) is not None:
            for text in (*THINKING.values(), *farewells(NATURAL).values()):
                await self._line_pcm(p, text)

        # Pre-render known fixed phrases through the talker's fixed() when the Caramel engine
        # is ready, so refusals and control cues cost nothing to start. For Kokoro, app.py
        # handles pre-rendering via warm_phrase_cache / tts_engine.prerender_phrase.
        if own_voice:
            from app.local.gate import (  # lazy
                ACTION_CLAIM_PHRASE,
                CLASSROOM_REFUSAL_PHRASE,
                DEFAULT_REFUSAL_PHRASE,
                SENIORCARE_ESCALATION_PHRASE,
            )
            from app.local.voice.controls import ACK_CUE, ALT_CUE  # lazy

            for phrase in (DEFAULT_REFUSAL_PHRASE, CLASSROOM_REFUSAL_PHRASE,
                           SENIORCARE_ESCALATION_PHRASE, ACTION_CLAIM_PHRASE,
                           ACK_CUE, ALT_CUE):
                if phrase:
                    try:
                        await p.talker.fixed(phrase)
                    except Exception:  # noqa: BLE001
                        log.exception("voice host: a fixed phrase could not be pre-rendered")

    @staticmethod
    async def _flush_gate_records(p: VoicePorts, turn, verdict: tuple[str, str] | None,
                                  ended: str) -> None:
        """Hand the reply's gate journal and its outcome to the store's ledger.

        flush_gate_records extends the SessionStore port in this server and writes once per
        reply, so the call in the `finally` of a reply does the work only when the one on the
        way out did not happen or failed. A store without it keeps no gate records."""
        flush = getattr(p.store, "flush_gate_records", None)
        if flush is None:
            return
        decision, category = verdict or (None, None)
        try:
            await flush(turn, decision=decision, category=category, ended=ended)
        except Exception:
            log.exception("voice host: gate records not written meeting_id=%s turn=%d",
                          turn.session_id, turn.turn_n)

    @staticmethod
    async def _settle(speak: asyncio.Task, *, interrupted: bool):
        """The reply stage's outcome; after an interruption the stage is cancelled if it is still
        running, and None is returned for it."""
        if interrupted and not speak.done():
            speak.cancel()
        try:
            return await speak
        except asyncio.CancelledError:
            if not interrupted:
                raise
            return None

    @staticmethod
    async def _until_ended(p: VoicePorts, speak: asyncio.Task):
        """Without the barge-in watch: wait for the reply stage, or for End from the app.

        Returns an empty pre-roll when the session was ended (the reply is then interrupted like
        a barge-in interrupts it), None when the reply stage finished first."""
        session = current_session()
        if session is None:
            return None
        ended = asyncio.ensure_future(session.stop_event.wait())
        try:
            await asyncio.wait({speak, ended}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ended.cancel()
        if session.stop_requested:
            p.audio_out.stop_playback()
            return np.zeros(0, dtype=np.float32)
        return None

    async def _watch_barge_in(self, p: VoicePorts, audio_q, speak: asyncio.Task):
        """Stage barge-in: read capture until the reply has been generated and played.

        Returns the capture held from just before the interruption (the start of the
        interjection, for the next turn), or None when the reply played to its end.
        Playback is stopped here, on the frame that decides, before anything else runs.
        End from the app interrupts the reply the same way (an empty pre-roll). While the session
        is muted capture is read but not fed to the detector: a muted person cannot interrupt.
        """
        out = p.audio_out
        session = current_session()
        detector = BargeInDetector(SAMPLE_RATE)
        held: deque = deque(maxlen=max(1, BARGE_IN_PRE_ROLL_MS * SAMPLE_RATE
                                       // (1000 * CHUNK_FRAMES)))
        while not (speak.done() and not out.is_playing):
            if session is not None and session.stop_requested:
                out.stop_playback()
                return np.zeros(0, dtype=np.float32)
            try:
                chunk = await asyncio.wait_for(audio_q.get(), timeout=BARGE_IN_POLL_S)
            except asyncio.TimeoutError:
                continue
            if session is not None and session.muted:
                continue
            held.append(chunk)
            for event in detector.feed(chunk, playing=out.is_playing):
                if event == BARGE_IN:
                    out.stop_playback()
                    log.info("voice host: barge-in, playback stopped")
                    return np.concatenate([np.asarray(c, dtype=np.float32) for c in held])
                if event in (BACKCHANNEL, OVERLAP):
                    log.info("voice host: %s during reply, keeping the floor", event)
        return None

    # ------------------------------------------------------------------ initiated speech

    def on_session_open(self, listener: Callable[[str | None], None]) -> None:
        """Call `listener(tenant)` each time a session opens (the scheduler then hands over the
        lines owed to that tenant, said at the end of the session's first reply)."""
        self._session_listeners.append(listener)

    def _session_opened(self, session: SessionContext) -> None:
        for listener in list(self._session_listeners):
            try:
                listener(session.tenant)
            except Exception:
                log.exception("voice host: a session-open listener failed")

    def _for_tenant(self, tenant: str | None) -> bool:
        """True when the device works for `tenant` now (always, with isolation off)."""
        if not self.bound:
            return False
        return not self._scope.tenant_required or self._binding.tenant == tenant

    async def speak_initiated(self, u: Initiated) -> InitiatedResult:
        """Say `u` on this device, if and when it may be said. Returns what became of it."""
        while True:
            if not self._for_tenant(u.tenant):
                return InitiatedResult(False, True, "tenant_not_bound")
            if self.ports is None:
                return InitiatedResult(False, True, "voice_not_ready")
            if self._open is not None or self._claimed:
                fut = asyncio.get_running_loop().create_future()
                self._initiated.append((u, fut))
                result = await fut
                if result is not None:
                    return result
                continue                # the session ended first: say it with none open
            if not await self._quiet_room():
                return InitiatedResult(False, True, "person_speaking")
            async with self._initiated_lock:
                if self._open is not None or self._claimed:
                    continue
                result, _ = await self._say_initiated(
                    self.ports, u, watch=self.state == WakeState.ARMED)
                return result

    async def _quiet_room(self) -> bool:
        """Wait until capture has held no voice for INITIATED_QUIET_S; False past the hold."""
        clock, waited = self.ports.clock, 0.0
        while (self._last_voice_mono is not None
               and clock.mono_ms() / 1000 - self._last_voice_mono < INITIATED_QUIET_S):
            if waited >= self.initiated_hold_s:
                return False
            await asyncio.sleep(INITIATED_POLL_S)
            waited += INITIATED_POLL_S
        return True

    async def _speak_queued(self, p: VoicePorts, audio_q,
                            session: SessionContext) -> np.ndarray | None:
        """Say the initiated lines that waited for this turn to end. Returns the capture held
        when someone interrupted one (the next turn opens with it), else None."""
        pre_roll = None
        while self._initiated and pre_roll is None and not session.stop_requested:
            u, fut = self._initiated.pop(0)
            if fut.done():
                continue
            if self._scope.tenant_required and u.tenant != session.tenant:
                fut.set_result(InitiatedResult(False, True, "tenant_not_bound"))
                continue
            try:
                result, pre_roll = await self._say_initiated(p, u, audio_q=audio_q)
            except Exception:
                log.exception("voice host: an initiated line failed")
                result = InitiatedResult(False, True, "failed")
            fut.set_result(result)
        return pre_roll

    async def _say_initiated(self, p: VoicePorts, u: Initiated, *, audio_q=None,
                             watch: bool = False) -> tuple[InitiatedResult, np.ndarray | None]:
        """Gate, then the chime and the line. The gate's evaluations are recorded in a ledger
        of their own (the store's record_initiated). Returns the result and the capture held
        if someone started speaking over it (playback was stopped at once)."""
        from app.local.voice.adapters.gate_policy import TurnGate  # lazy: boundary test

        gate = TurnGate(p.gate)
        text, refused = None, None
        for candidate in (u.line, u.neutral):
            if not candidate:
                continue
            try:
                verdict = gate.check(candidate, (), user_text="")
            except Exception:  # noqa: BLE001 - journalled; fail closed, nothing is said
                refused = refused or "gate_error"
                break
            if verdict.decision == GATE_PASS:
                text = candidate
                break
            refused = refused or verdict.category
        pre_roll = None
        if text is not None:
            speak = asyncio.create_task(self._chime_and_say(p, text), name="voice-initiated")
            own = None
            if audio_q is None and watch and self._barge_in_enabled(p):
                own = audio_q = p.audio_in.subscribe()
            try:
                if audio_q is not None and self._barge_in_enabled(p):
                    pre_roll = await self._watch_barge_in(p, audio_q, speak)
                if pre_roll is not None:
                    speak.cancel()
                await asyncio.gather(speak, return_exceptions=True)
            finally:
                if own is not None:
                    p.audio_in.unsubscribe(own)
                if not speak.done():
                    speak.cancel()
        whole = text is not None and text == u.line
        decision = GATE_PASS if whole else ("replace" if text else "refuse")
        category = "ok" if whole else (refused or "gate_refused")
        record = getattr(p.store, "record_initiated", None)
        if record is not None:
            try:
                await record(u.item_id, gate.events, decision=decision, category=category)
            except Exception:
                log.exception("voice host: initiated gate records not written item=%s",
                              u.item_id)
        reason = "spoken" if whole else ("neutral" if text else "gate_refused")
        log.info("voice host: initiated line item=%s outcome=%s interrupted=%s", u.item_id,
                 reason, pre_roll is not None)
        return InitiatedResult(spoken=text is not None, owed=False, reason=reason,
                               text=text), pre_roll

    @staticmethod
    async def _chime_and_say(p: VoicePorts, text: str) -> None:
        try:
            await p.audio_out.play_file(CHIME_DUE)
        except Exception:
            log.debug("voice host: due chime failed (non-critical)")
        pcm = await p.talker.synthesize(text)
        await p.audio_out.play(pcm, p.talker.sample_rate)

    # ------------------------------------------------------------------ hooks

    @property
    def muted(self) -> bool:
        """True while the running session is muted from the app."""
        return self._open is not None and self._open.muted

    async def end_session(self, wait_s: float = END_WAIT_S) -> bool:
        """End the running session now (End in an app). False when none is running.

        Playback stops before anything else; the session is asked to stop and closes through the
        stop phrase's path, a reply in progress ending as an interruption. Waits up to `wait_s`
        for the session to close, so the state returned after it is the listener's again."""
        session = self._open
        if session is None and not self._claimed:
            return False
        if self.ports is not None:
            self.ports.audio_out.stop_playback()
        if session is not None:
            session.request_stop()
        else:
            self._stop_pending = True        # still opening: it stops as soon as it is open
        log.info("voice host: end requested from the app meeting_id=%s",
                 session.session_id if session is not None else None)
        deadline = time.monotonic() + wait_s
        while (self._claimed or self._open is not None) and time.monotonic() < deadline:
            await asyncio.sleep(END_POLL_S)
        return True

    def set_muted(self, muted: bool) -> bool:
        """Mute or unmute the running session (Mute in an app). Returns whether it is muted now:
        False when no session is running, since mute lasts only as long as its session."""
        session = self._open
        if session is None or session.stop_requested:
            return False
        session.muted_until = time.monotonic() + MUTE_HOLD_S if muted else None
        log.info("voice host: %s from the app meeting_id=%s", "muted" if muted else "unmuted",
                 session.session_id)
        return session.muted

    async def start_now(self) -> str | None:
        """Start a session because a person asked for one (a button in an app), with no wake
        phrase. The wake listener is left as it was: a device that was off is off again when the
        session ends, so a person who prefers the button never has an open microphone between
        sessions. Returns the session id once known."""
        if self.state == WakeState.LISTENING or self._claimed:
            raise SessionInProgressError("a voice session is already running")
        self._device_binding()              # refused before any model is loaded
        await self._ready()
        return await self.trigger()

    async def trigger(self) -> str | None:
        """Start a session without a wake. Returns the session id once known."""
        if self.ports is None:
            raise RuntimeError("voice host is not ready")
        p = self.ports
        binding = self._device_binding()    # refused here, before a task or a subscription
        off = self.state == WakeState.OFF
        audio_q = p.audio_in.subscribe()
        # Taken now, not when the task below first runs: a bind landing in between would give
        # the device to someone else while this session opens for `binding`. Released when the
        # session ends.
        self._claimed = True

        async def _session() -> None:
            try:
                await self.run_session(audio_q, score=1.0, binding=binding)
            except Exception:
                log.exception("voice host: triggered session failed")
            finally:
                # The trigger path never goes through the armed loop, so reset here, to what the
                # wake listener was before: armed stays armed, off stays off.
                self._claimed = False
                self.set_state(WakeState.OFF if off else self._resting_state())
                self._publish_device("wake_state", self.snapshot())
                p.audio_in.unsubscribe(audio_q)

        asyncio.create_task(_session(), name="trigger-session")
        for _ in range(TRIGGER_POLL_TRIES):
            await asyncio.sleep(TRIGGER_POLL_S)
            if self._state.get("meeting_id"):
                return self._state["meeting_id"]
        return None

    def on_capture_health(self, event) -> None:
        """CaptureHealth from the capture watchdog. After a reopen the gate is reset on the next
        frame, since the detector still holds features from before the gap. A reopen that failed,
        and a stream that stalled or went silent, mean nothing hears the person: the state says so
        until the watchdog reports sound again ("restored")."""
        if event.action == "restored":
            self._set_problem(None)
        elif event.action == "reopen_failed":
            self._set_problem(NO_MICROPHONE)
        elif event.action == "reopened" and event.issue in ("stall", "silence"):
            self._set_problem(NO_SOUND)
        if event.action == "reopened":
            self._capture_reset_pending = True
            log.info("voice host: capture recovered issue=%s; wake gate reset on next frame",
                     event.issue)
        elif event.action == "reopen_failed":
            log.warning("voice host: capture reopen failed issue=%s; watchdog will retry",
                        event.issue)
        self._publish_device("capture_health", {"issue": event.issue, "action": event.action,
                                         "value": event.value})
