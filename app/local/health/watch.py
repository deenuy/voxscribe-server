"""Looks at this computer every few seconds. A change of the network is a line at once, with its time. Otherwise there is one line a minute."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from app.local.health import look
from app.local.health.diary import Diary

log = logging.getLogger("app.local.health")

MAC_MINI, MACBOOK = "mac_mini", "macbook"
SAMPLE, CHANGE = "sample", "change"
EVERY_S, MINUTE_S, OUTSIDE_S = 5.0, 60.0, 15.0
AT_ONCE = 200                   # lines that are handed over together
# What counts as a change, by the name that `changed` says. Signal and load go up and down and do not.
CHANGES = {"link": "link_up", "kind": "link_kind", "address": "address_hash", "router": "router_ok", "internet": "internet_ok", "channel": "channel", "access_point": "access_point", "audio_device": "audio_device"}


def changed(before: dict | None, now: dict) -> list[str]:
    """What differs, where both are known. Nothing when there was nothing before."""
    return [] if before is None else [name for name, field in CHANGES.items()
                                      if before.get(field) != now.get(field) and (field == "link_up" or None not in (before.get(field), now.get(field)))]


class Watch:
    """`take` gets lines, oldest first, and returns whether they are kept. What only the program knows comes from `beside()` at each look (the open conversation,
    the sound device) and from `measured()` when a line is made (the calls in line). `peer`: the other computer, as (name, port)."""

    def __init__(self, machine: str, folder: Path, take: Callable[[list[dict]], Awaitable[bool]], *, beside: Callable[[], dict] = dict, measured: Callable[[], dict] = dict, peer: tuple[str, int] | None = None) -> None:
        self._machine, self._take, self._beside, self._measured, self._peer = machine, take, beside, measured, peer
        self._salt, self._diary, self._processor = look.Salt(folder / "health.salt"), Diary(folder / "health.jsonl"), look.Processor()
        self._known: dict | None = None         # the network as it was
        self._sampled = self._asked_outside = float("-inf")
        self._not_before = 0.0
        self._address: str | None = None
        self._router: str | None = None
        self._link: str | None = None

    async def run(self) -> None:
        while True:
            try:
                await self.round()
            except Exception as exc:  # noqa: BLE001 - the next look comes, and nobody waits for this one
                log.warning("health: a look failed error=%s", type(exc).__name__)
            await asyncio.sleep(EVERY_S)

    async def round(self) -> dict | None:
        """One look. The line that it made, if it made one."""
        at, beside = datetime.now(UTC), self._beside()
        line = await asyncio.to_thread(self._look, at, beside)
        if self._diary.count and (line is not None or time.monotonic() >= self._not_before):
            self._not_before = time.monotonic() + MINUTE_S       # when it is not taken now
            lines = await asyncio.to_thread(self._diary.first, AT_ONCE)
            if await self._take(lines):
                await asyncio.to_thread(self._diary.taken, AT_ONCE)
                self._not_before = 0.0
        return line

    def _look(self, at: datetime, beside: dict) -> dict | None:
        now = self._network()
        device = beside.pop("audio_name", None)
        now["audio_device"] = f"{look.device_kind(device)} {self._salt.of(device)}" if device else None
        what, due = changed(self._known, now), time.monotonic() - self._sampled >= MINUTE_S
        self._known = now
        if not what and not due:
            return None
        line = {"id": str(uuid.uuid4()), "sampled_at": at.isoformat(), "machine": self._machine, "reason": CHANGE if what else SAMPLE, "changed": what, **now, **beside, **self._measured()}
        if self._peer is not None:
            line["peer_rtt_ms"] = look.there_and_back(*self._peer)
        if due:
            self._sampled = time.monotonic()
            line["cpu_pct"], line["gpu_pct"] = self._processor.busy(), look.graphics()
            line["ram_mb"], line["swap_mb"] = look.memory()
        self._diary.add(line)
        return line

    def _network(self) -> dict:
        address = look.address()
        minute = time.monotonic() - self._sampled >= MINUTE_S
        if address != self._address or minute or self._router is None:
            self._address, (self._router, self._link) = address, look.route() if address else (None, None)
        wireless = look.wifi() if address else {"name": None, "signal": None, "channel": None, "point": None}
        router = look.answers(self._router, *look.ROUTER_PORTS) if self._router else None if address else False
        outside = (self._known or {}).get("internet_ok")
        if not address:
            outside = False
        elif outside is not True or router is not True or time.monotonic() - self._asked_outside >= OUTSIDE_S:
            self._asked_outside, outside = time.monotonic(), look.answers(*look.OUTSIDE)
        kind = look.kind_of(self._link, wireless["name"])
        air = kind == look.WIFI
        return {"link_up": address is not None, "link_kind": kind, "signal_dbm": wireless["signal"] if air else None, "channel": wireless["channel"] if air else None,
                "address_hash": self._salt.of(address), "access_point": self._salt.of(wireless["point"]) if air else None, "router_ok": router, "internet_ok": outside}
