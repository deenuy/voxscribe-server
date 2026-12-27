"""Which voice speaks: the one place the voice provider setting becomes a talker.

The host asks `build_talker` for its talker and names no provider. Kokoro is always built: it is
the voice when Kokoro is selected, and the fallback the Caramel-2 adapter speaks with whenever
Caramel cannot (not on Apple Silicon, MLX absent, weights missing or not matching, a failed load).
`status` is what health reports: the voice asked for, the voice speaking, and why they differ.
"""
from __future__ import annotations

import logging
import platform
import sys
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from app.local import tts_engine
from app.local.voice.adapters.tts_kokoro import KokoroTalker

log = logging.getLogger("app.local.tts")

KOKORO = "kokoro"
CARAMEL = "caramel"
SYSTEM = "system"          # the platform's own voice, when Kokoro's model files are absent too


@dataclass(frozen=True)
class VoiceStatus:
    requested: str
    active: str
    voice: str
    reason: str = ""


_recorded: VoiceStatus | None = None      # set once a talker is built in this process


def reset() -> None:
    """Forget the recorded status (tests)."""
    global _recorded
    _recorded = None


def _requested(settings) -> str:
    return getattr(settings, "voice_provider", KOKORO) or KOKORO


def _apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def weights_dir(settings) -> Path:
    """The Caramel weights folder: the setting when given, else core's folder for its revision."""
    configured = getattr(settings, "caramel_weights_dir", "")
    if configured:
        return Path(configured).expanduser()
    from voxscribe.tts.caramel import weights

    return weights.default_dir()


def preflight(settings) -> str:
    """Why Caramel cannot run on this machine, or "" when it can. Loads nothing, reads no weight."""
    if not _apple_silicon():
        return f"the Caramel voice needs macOS on Apple Silicon, this is {sys.platform} " \
               f"{platform.machine()}"
    if find_spec("mlx") is None:
        return "MLX is not installed (uv sync --extra all --extra caramel)"
    try:
        from voxscribe.tts.caramel import weights

        folder = weights_dir(settings)
        gone = weights.missing(folder)
    except Exception as exc:  # noqa: BLE001 - an old core, or an unreadable manifest
        return f"the voxscribe.tts.caramel package cannot be used: {type(exc).__name__}: {exc}"
    if gone:
        return f"the Caramel weights are missing {', '.join(gone)} in {folder} " \
               f"(uv run python -m voxscribe.tts.caramel.provision)"
    return ""


def _record(requested: str, active: str, voice: str, reason: str) -> None:
    global _recorded
    _recorded = VoiceStatus(requested=requested, active=active, voice=voice, reason=reason)


def _spoken_by_kokoro(requested: str, reason: str) -> VoiceStatus:
    if tts_engine.kokoro_available():
        return VoiceStatus(requested, KOKORO, tts_engine.KOKORO_VOICE, reason)
    why = "the Kokoro model files are not installed, so the system voice speaks"
    return VoiceStatus(requested, SYSTEM, tts_engine.SAY_VOICE, f"{reason}; {why}" if reason else why)


def build_talker(settings, *, get_voice_speed, voice_text=None):
    """The talker the setting names, with Kokoro behind it. `voice_text(text, provider)` is the
    text a provider's voice is given for an approved clause; each talker gets it bound to its own
    provider, because the pronunciation entries differ by voice. Without one, numbers are still
    written out as words."""
    from functools import partial

    from app.local.voice import expression

    if voice_text is None:
        voice_text = partial(expression.voice_text, natural=False)
    hook = voice_text
    kokoro = KokoroTalker(get_voice_speed=get_voice_speed,
                          pronounce=lambda text: hook(text, KOKORO))
    requested = _requested(settings)
    if requested != CARAMEL:
        _record(requested, KOKORO, tts_engine.KOKORO_VOICE, "")
        return kokoro
    reason = preflight(settings)
    if reason:
        log.warning("tts: the Caramel voice cannot run here, Kokoro speaks: %s", reason)
        _record(requested, KOKORO, tts_engine.KOKORO_VOICE, reason)
        return kokoro

    from app.local.voice.adapters.tts_caramel import CaramelTalker  # imports no model library

    talker = CaramelTalker(
        weights_dir=weights_dir(settings), fallback=kokoro,
        voice=getattr(settings, "caramel_voice", "caramel-2-female"),
        voices_dir=getattr(settings, "caramel_voices_dir", "") or None,
        memory_limit_gb=float(getattr(settings, "caramel_memory_limit_gb", 6.0)),
        get_voice_speed=get_voice_speed, pronounce=lambda text: hook(text, CARAMEL),
        on_status=lambda active, voice, why: _record(requested, active, voice, why))
    now = talker.status
    _record(requested, now.active, now.voice, now.reason)
    return talker


def status(settings) -> VoiceStatus:
    """What health reports: the status a built talker recorded, else what preflight says."""
    requested = _requested(settings)
    found = _recorded
    if found is None or found.requested != requested:
        reason = preflight(settings) if requested == CARAMEL else ""
        if requested == CARAMEL and not reason:
            return VoiceStatus(requested, CARAMEL, getattr(settings, "caramel_voice", ""), "")
        return _spoken_by_kokoro(requested, reason)
    if found.active == KOKORO:
        return _spoken_by_kokoro(requested, found.reason)
    return found


def active_provider(settings) -> str:
    """The voice provider that is actually speaking, never raises.

    Returns 'caramel' only when Caramel was requested AND is confirmed running (either a
    talker was already built, or preflight says it can run here). When Caramel was requested
    but cannot run (not Apple Silicon, MLX absent, weights missing, failed load), Kokoro is
    the fallback and 'kokoro' is returned. This is the single authoritative answer to
    "which provider is speaking right now" and must be called from both the router and scope.
    """
    try:
        return status(settings).active
    except Exception:
        return KOKORO


def health(settings) -> dict:
    """The `providers.tts` entry of /v1/health: ok when the voice asked for is the one speaking."""
    found = status(settings)
    return {"ok": found.active == found.requested, "name": f"{found.active}:{found.voice}",
            "requested": found.requested, "reason": found.reason}
