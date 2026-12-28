"""How loud the person and the assistant are, for the app that shows a conversation.

    {"event": "wake.level", "data": {"you": 0.42, "vox": 0.0}}      about twelve times a second, while a conversation runs

Two numbers from 0 to 1 and nothing else: no sound leaves this program, and none can be made again from them. The person's is
the microphone after the echo of the assistant was taken out, the assistant's is what the speaker is given at that moment. Both
are read beside the conversation, from what the ports offer anyway: listening and speaking do not wait for this, and a fault in
it ends the picture and not the conversation.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import numpy as np

log = logging.getLogger("app.local.voice_client")

EVERY_S = 0.08
QUIET_DB, LOUD_DB = -55.0, -15.0    # what is shown as nothing and as full


def level(samples: np.ndarray) -> float:
    """Loudness as an ear takes it: even steps for even steps in decibels."""
    if not len(samples):
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    if not np.isfinite(rms) or rms <= 0.0:
        return 0.0
    return round(min(1.0, max(0.0, (20.0 * float(np.log10(rms)) - QUIET_DB) / (LOUD_DB - QUIET_DB))), 2)


class Levels:
    def __init__(self, ports, publish: Callable[[str, dict], None], *, muted: Callable[[], bool], every_s: float = EVERY_S) -> None:
        self._in, self._out = ports.audio_in, ports.audio_out
        self._publish, self._muted, self._every_s = publish, muted, every_s
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="voice-levels")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        heard = self._in.subscribe()
        quiet = {"you": 0.0, "vox": 0.0}
        last = quiet
        try:
            while True:
                await asyncio.sleep(self._every_s)
                now = {"you": self._you(heard), "vox": self._vox()}
                if now != quiet or last != quiet:       # silence is said once
                    self._publish("wake.level", now)
                last = now
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - it is only a picture
            log.warning("voice levels: stopped error=%s", type(exc).__name__)
        finally:
            self._in.unsubscribe(heard)

    def _you(self, heard: asyncio.Queue) -> float:
        chunks = []
        while not heard.empty():
            chunks.append(np.asarray(heard.get_nowait(), dtype=np.float32).reshape(-1))
        # Without a canceller the microphone also hears the assistant: then only one of the two can be told at a time.
        if not chunks or self._muted() or self._in.capture_muted() or (self._out.is_playing and not self._in.echo_cancelled):
            return 0.0
        return level(np.concatenate(chunks))

    def _vox(self) -> float:
        if not self._out.is_playing:
            return 0.0
        played = np.asarray(self._out.playback_ref(), dtype=np.float32).reshape(-1)
        return level(played[-int(self._in.sample_rate * self._every_s):])
