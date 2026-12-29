"""The thinking line of a voice reply (PL67), and the spoken opener that takes its place (VOX-PSN-008).

A line is said when the reply's speech has not started in time. Without the spoken opener it is one of expression.THINKING. With it,
the line is the opener of the question, rendered when the call starts and kept for that call only (warm_speech.py). A line that is not
ready is not said, and every line passes the gate before it plays. Lines are spoken by the host's audio port, never replayed.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("app.local.voice.host")      # the host's name: its logs are read there
OPENER = "opener"                                      # session.last_thinking of a spoken opener


def opening(session) -> bool:
    return bool(getattr(getattr(session, "settings", None), "opener_texts", ()))


async def line(after_s: float, line_pcm, p, session, turn_gate, speaker, turn_end_ms: int, turn_n: int) -> None:
    from app.local.voice import warm_speech  # lazy: boundary test
    from app.local.voice.expression import THINKING, pick  # lazy: boundary test

    due_s = after_s - (p.clock.mono_ms() - turn_end_ms) / 1000
    try:
        await asyncio.wait_for(speaker.worded.wait(), timeout=max(0.0, due_s))
        return                       # the reply has its words in time: nothing to say
    except asyncio.TimeoutError:
        pass
    spoken = opening(session)
    if spoken:
        text, named = warm_speech.line_for(turn_n, session.settings.opener_name or "", session.openers.get("named", False))
        name, pcm = OPENER, session.openers.get("clips", {}).get(text)
    else:
        name = pick(THINKING, session.last_thinking)
        if name is None:
            return
        text = THINKING[name]
        pcm = await line_pcm(p, text)
    if pcm is None or not getattr(pcm, "size", len(pcm)):
        return
    async with speaker.lock:
        if speaker.started.is_set() or speaker.worded.is_set():
            return                               # the reply got there while it loaded
        if turn_gate.scripted(text) is None:
            log.info("voice host: thinking=%s refused by the gate turn=%d", name, turn_n)
            return
        await p.audio_out.play(pcm, p.talker.sample_rate)
    session.last_thinking = name
    if spoken:
        session.openers.update(named=named, line=text)
    log.info("voice host: thinking=%s turn=%d at +%d ms from turn end", name, turn_n, p.clock.mono_ms() - turn_end_ms)


async def warm_openers(session, p, line_pcm) -> None:
    """Renders this call's spoken openers in the talker's voice when the call starts. A line that fails is simply not said."""
    clips = session.openers.setdefault("clips", {})
    for text in session.settings.opener_texts:
        pcm = await line_pcm(p, text)
        if pcm is not None and getattr(pcm, "size", len(pcm)):
            clips[text] = pcm
    log.info("voice host: openers ready lines=%d", len(clips))
