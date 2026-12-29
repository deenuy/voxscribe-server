"""Words dictated into a field (`WS /v1/dictation`): sound in, text out, and nothing kept.

The recognizer is the one that writes the transcripts of recordings, with its language and its turn detection, cut into
the same pieces (live_support.py). The sound is in memory while it is worked on and nowhere else. There is no meeting and
no row, and neither sound nor words go into a log, a trace or an event: only how long it was and why it ended.

It ends when the person says so, after two seconds of silence behind their words, after ten seconds in which nothing was
said, after sixty in any case, when a conversation with Vox begins, and when the same person begins another one.
"""
from __future__ import annotations

from app.local.live_support import build_live_transcriber

LIMIT_MS = 60_000
QUIET_MS = 2_000
NOTHING_MS = 10_000
RATE = 16_000                       # 16-bit mono, the only sound that is taken
BYTES_PER_S = 2 * RATE

STOPPED, SILENCE, NOTHING, TIME, CONVERSATION, REPLACED = "stopped", "silence", "nothing", "time", "conversation", "replaced"


class Dictation:
    """One of them. `push` and `finish` recognize speech, which takes time: call them in a thread, one after the other."""

    def __init__(self, asr, settings) -> None:
        self._tr = build_live_transcriber(settings, asr, "dictation")
        self._said: list[str] = []
        self._open = ""             # the piece that is still being said
        self._spoke_at = 0          # where speech was last heard

    @property
    def text(self) -> str:
        return " ".join(filter(None, (*self._said, self._open)))

    @property
    def ms(self) -> int:
        return self._tr.elapsed_ms

    def push(self, pcm: bytes) -> str | None:
        """Take a piece of sound. Returns why the dictation is over, or None while it goes on."""
        self._take(self._tr.push_audio(0, pcm))
        for segment in self._tr.pop_partials():
            self._open = segment.text
        if self._tr.in_speech and self._tr.silence_start_ms is None:
            self._spoke_at = self.ms
        if self.ms >= LIMIT_MS:
            return TIME
        quiet = self.ms - self._spoke_at
        if self.text and quiet >= QUIET_MS:
            return SILENCE
        return NOTHING if not self.text and quiet >= NOTHING_MS else None

    def finish(self) -> str:
        """The whole text, with the words that were still open."""
        self._take(self._tr.flush())
        return self.text

    def _take(self, segments) -> None:
        if segments:
            self._said += [s.text for s in segments]
            self._open = ""


class Dictations:
    """Who is dictating now: one at a time for a person. A newer one ends the older, so one that a lost connection left
    behind never stands in the way, and only one microphone is ever listened to."""

    def __init__(self) -> None:
        self._now: dict[str | None, object] = {}

    @classmethod
    def of(cls, app) -> Dictations:
        if getattr(app.state, "dictations", None) is None:
            app.state.dictations = cls()
        return app.state.dictations

    def begin(self, tenant: str | None) -> object:
        mine = self._now[tenant] = object()
        return mine

    def current(self, tenant: str | None, mine: object) -> bool:
        return self._now.get(tenant) is mine

    def end(self, tenant: str | None, mine: object | None = None) -> None:
        """`mine` None: whoever it is, as when everything of a person is erased."""
        if mine is None or self.current(tenant, mine):
            self._now.pop(tenant, None)


def _voice_host(app, tenant: str | None):
    """The engine's own microphone, when it listens for this person."""
    host = getattr(app.state, "voice_host", None)
    return host if host is not None and host.binding.tenant == tenant else None


def in_conversation(app, tenant: str | None) -> bool:
    """Whether a conversation with Vox is open. It comes first."""
    host, sessions = _voice_host(app, tenant), getattr(app.state, "client_sessions", None)
    return host is not None and str(getattr(host.state, "value", host.state)) == "listening" or sessions is not None and sessions.talking(tenant)


def set_wake_aside(app, tenant: str | None, seconds: float) -> None:
    """What is dictated is no wake phrase, also where the engine has a microphone of its own (voice/held.py)."""
    if (host := _voice_host(app, tenant)) is not None:
        host.held.hold(seconds)
