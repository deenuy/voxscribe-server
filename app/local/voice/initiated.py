"""A line the device says without being asked: what it is, what became of it, and playing it (PL46, VOX-NTF-002).

Said is a word for the end of a line. `chime_and_say` returns when the audio is queued, which is before most of it is
heard, so `until_played` waits for the audio engine's own word that the last sample is out.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from voxscribe.session.ports import SpokenClause

log = logging.getLogger("app.local.voice.host")

POLL_S = 0.05
STOPPED_POLLS = 3               # not playing for this many looks in a row, and never reported as played: it was stopped


@dataclass(frozen=True)
class Initiated:
    """`line` is said if the gate passes it; otherwise `neutral` (the due time only), if that passes; otherwise nothing.
    `tenant` is whose item it is: only their device says it."""

    item_id: str
    tenant: str | None
    line: str
    neutral: str | None = None


@dataclass(frozen=True)
class InitiatedResult:
    """What became of an initiated line. `owed`: not said now, to be said at the next session.

    reason  spoken | neutral (the gate refused the words; the time was said) | gate_refused
            (nothing passed) | tenant_not_bound | voice_not_ready | person_speaking | failed
    spoken  it was begun, whatever came after
    whole   it was played to its end: nobody spoke over it and nothing stopped it"""

    spoken: bool
    owed: bool
    reason: str
    text: str | None = None
    whole: bool = True


async def chime_and_say(ports, text: str, chime: str, played: asyncio.Event) -> None:
    try:
        await ports.audio_out.play_file(chime)
    except Exception:  # noqa: BLE001 - the line matters more than its chime
        log.debug("voice host: due chime failed (non-critical)")
    pcm, rate = await ports.talker.synthesize(text), ports.talker.sample_rate

    async def one():
        yield pcm

    await ports.audio_out.play_clause(SpokenClause(text=text, sample_rate=rate, audio=one()), on_played=played.set)


async def until_played(out, played: asyncio.Event) -> bool:
    """True once the last sample was played; False when the playback was stopped before that."""
    stopped = 0
    while not played.is_set() and stopped < STOPPED_POLLS:
        stopped = 0 if out.is_playing else stopped + 1
        try:
            await asyncio.wait_for(played.wait(), POLL_S)
        except TimeoutError:
            continue
    return played.is_set()
