"""Never silent while an answer is owed, also when the Mac has no memory left for the voice.

The voice's model is large and the Mac runs everything else the person has open. In one conversation its model was pushed out of memory between
two answers: the words were there after a second and the voice began ten seconds later. So:

    lines           one short line that was made before and lies ready as sound is said when the answer has no sound after FIRST_S, and another
                    one at AGAIN_S. They need no model. They say that it takes a moment and nothing else, which is why the client may say them
                    although the engine did not send them (VOX-RPL-013)
    beforehand()    the voice does a moment of work as soon as the person begins to talk: what was pushed out comes back while they speak
    begun()         how long the voice took, and how much of it was out of memory when its words arrived. Numbers alone, in the client's log
"""
from __future__ import annotations

import asyncio
import contextlib
import logging

from app.local.voice.adapters import mlx_memory
from app.local.voice.expression import THINKING, pick

log = logging.getLogger("app.local.voice_client")
FIRST_S, AGAIN_S = 2.5, 7.0         # after the end of the turn. Each at most once for an answer
SLOW_MS = 1500                      # a voice that takes longer is a warning in the log
POLL_S = 0.05
LINES = {name: THINKING[name] for name in ("one_moment", "just_a_second")}


async def prepare(talker) -> None:
    """Make the lines that are not there yet, in the voice of this conversation."""
    held, line = getattr(talker, "held", None), getattr(talker, "line", None)
    if held is not None and line is not None:
        for text in LINES.values():
            if held(text) is None:
                await line(text)


async def beforehand(p) -> None:
    """Waits until the person talks, then lets the voice do a moment of work. Cancelled when the answer is asked for; its sound is never played."""
    while not getattr(p.speech, "speaking", False):
        await asyncio.sleep(POLL_S)
    touch = getattr(p.talker, "touch", None)
    if touch is not None:
        await touch()
        await prepare(p.talker)


async def lines(p, session, speaker, turn_end_ms: int, first_s: float, again_s: float) -> None:
    """Say a line at each of the two moments, unless the answer has its sound by then."""
    for due_s in (first_s, again_s):
        left = due_s - (p.clock.mono_ms() - turn_end_ms) / 1000
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(speaker.started.wait(), timeout=max(0.0, left))
            return
        held, name = getattr(p.talker, "held", None), pick(LINES, session.last_thinking)
        pcm = held(LINES[name]) if held is not None and name else None
        if pcm is None or not len(pcm):
            return
        async with speaker.lock:
            if speaker.started.is_set():
                return
            await p.audio_out.play(pcm, p.talker.sample_rate)
        session.last_thinking = name
        log.warning("voice: no sound of the answer yet, a held line was said after_ms=%d words_there=%s", p.clock.mono_ms() - turn_end_ms, speaker.worded.is_set())


async def begun(p, speaker, turn_n: int) -> None:
    await speaker.worded.wait()
    words, mem = p.clock.mono_ms(), mlx_memory.share()
    await speaker.started.wait()
    took = p.clock.mono_ms() - words
    log.log(logging.WARNING if took > SLOW_MS else logging.INFO, "voice: turn=%d voice_ms=%d held_mb=%s out_mb=%s model_mb=%s model_out_mb=%s pressure=%s",
            turn_n, took, *(mem if mem is not None else (None,) * 4), mlx_memory.pressure())
