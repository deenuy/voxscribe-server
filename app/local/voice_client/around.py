"""What this Mac says about whether somebody can be spoken to now (VOX-JDG-003).

Three questions, each answered yes, no or "cannot be known" (None). None of them needs a permission, opens the microphone
or reads what is on the screen:

    locked()                 is the screen locked. The session's own record of it
    idle_s()                 how long nobody touched the keyboard, the mouse or the trackpad. A number of seconds: which key
                             or where is not asked, and macOS does not tell
    microphone_elsewhere()   does another program record now. CoreAudio lists the programs that use sound and says of each
                             whether its input runs (macOS 14.2 and later). Which program it is stays here and is not logged

Siri listens for its own name with a service that is always on; it does not count, or nothing would ever be said.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
from ctypes import util
from typing import Protocol

log = logging.getLogger("app.local.voice_client")

ALWAYS_LISTENING = frozenset({"com.apple.CoreSpeech", "com.apple.corespeechd"})
_SYSTEM_OBJECT = 1
_ANY_INPUT = 0xFFFFFFFF
_UTF8 = 0x08000100


class Around(Protocol):
    def locked(self) -> bool | None: ...

    def idle_s(self) -> float | None: ...

    def microphone_elsewhere(self) -> bool | None: ...


class Unknown:
    """Where it cannot be found out."""

    def locked(self) -> None:
        return None

    def idle_s(self) -> None:
        return None

    def microphone_elsewhere(self) -> None:
        return None


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def _code(four: str) -> int:
    return int.from_bytes(four.encode(), "big")


class Mac:
    def __init__(self) -> None:
        self._cf = ctypes.CDLL(util.find_library("CoreFoundation"))
        self._app = ctypes.CDLL(util.find_library("ApplicationServices"))
        self._audio = ctypes.CDLL(util.find_library("CoreAudio"))
        self._app.CGEventSourceSecondsSinceLastEventType.restype = ctypes.c_double
        self._app.CGEventSourceSecondsSinceLastEventType.argtypes = [ctypes.c_int32, ctypes.c_uint32]
        self._app.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        self._cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        self._cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self._cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]
        self._cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]

    def locked(self) -> bool | None:
        session = self._app.CGSessionCopyCurrentDictionary()
        if not session:
            return None                     # nobody is signed in at this Mac's screen
        key = self._cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", _UTF8)
        try:
            value = self._cf.CFDictionaryGetValue(session, key)
            return bool(value and self._cf.CFBooleanGetValue(value))        # it is only there while it is locked
        finally:
            self._cf.CFRelease(key)
            self._cf.CFRelease(session)

    def idle_s(self) -> float | None:
        seconds = self._app.CGEventSourceSecondsSinceLastEventType(0, _ANY_INPUT)
        return seconds if seconds >= 0 else None

    def microphone_elsewhere(self) -> bool | None:
        programs = self._programs()
        if programs is None:
            return None
        for program in programs:
            running, pid = self._number(program, "piri"), self._number(program, "ppid")
            if running is None or pid is None:
                continue                    # it ended between the list and the question
            if running and pid != os.getpid() and self._bundle(program) not in ALWAYS_LISTENING:
                return True
        return False

    def _get(self, thing: int, selector: str, into, size: int) -> int | None:
        """The bytes written, or None when CoreAudio refuses."""
        length = ctypes.c_uint32(size)
        wrong = self._audio.AudioObjectGetPropertyData(
            thing, ctypes.byref(_Address(_code(selector), _code("glob"), 0)), 0, None, ctypes.byref(length), into)
        return None if wrong else length.value

    def _programs(self) -> list[int] | None:
        length = ctypes.c_uint32()
        if self._audio.AudioObjectGetPropertyDataSize(
                _SYSTEM_OBJECT, ctypes.byref(_Address(_code("prs#"), _code("glob"), 0)), 0, None, ctypes.byref(length)):
            return None                     # macOS before 14.2
        found = (ctypes.c_uint32 * (length.value // 4 + 8))()
        written = self._get(_SYSTEM_OBJECT, "prs#", found, ctypes.sizeof(found))
        return None if written is None else list(found[:written // 4])

    def _number(self, thing: int, selector: str) -> int | None:
        value = ctypes.c_uint32()
        return value.value if self._get(thing, selector, ctypes.byref(value), 4) == 4 else None

    def _bundle(self, program: int) -> str | None:
        name = ctypes.c_void_p()
        if self._get(program, "pbid", ctypes.byref(name), ctypes.sizeof(name)) is None or not name.value:
            return None
        try:
            text = ctypes.create_string_buffer(256)
            return text.value.decode() if self._cf.CFStringGetCString(name, text, len(text), _UTF8) else None
        finally:
            self._cf.CFRelease(name)


def this_machine() -> Around:
    if sys.platform != "darwin":
        return Unknown()
    try:
        return Mac()
    except (OSError, AttributeError, TypeError):
        log.warning("client: this Mac does not say whether somebody is there")
        return Unknown()


# Why nothing is said. A code each, for the engine, the log and the app, which has the sentence for it.
OFF, NOT_READY, NO_MICROPHONE = "off", "not_ready", "no_microphone"
MUTED, IN_CONVERSATION, PERSON_SPEAKING = "muted", "in_conversation", "person_speaking"
ASLEEP, LOCKED, LOCK_UNKNOWN = "asleep", "locked", "lock_unknown"
AWAY, AWAY_UNKNOWN = "away", "away_unknown"
MICROPHONE_IN_USE, MICROPHONE_UNKNOWN = "microphone_in_use", "microphone_unknown"

SOMEBODY_THERE_S = 300.0


def why_not(around: Around) -> str | None:
    """The first reason this Mac has against speaking now, or None. What cannot be known is a reason."""
    if (locked := _asked(around.locked)) is not False:
        return LOCK_UNKNOWN if locked is None else LOCKED
    idle = _asked(around.idle_s)
    if idle is None or idle > SOMEBODY_THERE_S:
        return AWAY_UNKNOWN if idle is None else AWAY
    if (elsewhere := _asked(around.microphone_elsewhere)) is not False:
        return MICROPHONE_UNKNOWN if elsewhere is None else MICROPHONE_IN_USE
    return None


def _asked(question):
    try:
        return question()
    except Exception as exc:  # noqa: BLE001 - not knowing is an answer, and it means silence
        log.warning("client: a question to this Mac failed: %s", type(exc).__name__)
        return None
