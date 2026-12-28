"""The line to the person's own Mac, for an app that runs only there.

The desktop app asks "is there anything for me?" (POST /v1/devices/link) and waits. The engine puts a request on that
line and gets the answer with the app's next question. So the Mac opens every connection itself, with the token it always
uses, and nothing listens on it.

    links_of(app).ready(service)                 the state the Mac reported, or AWAY
    links_of(app).ask(service, op, args, ...)    one request, bounded in time. Raises LinkFailed with a code

What the engine may ask for is a small fixed set of requests for each service (tools/things.py), never a command of the app
behind it. The Mac holds the same list and refuses the rest. Only what the app of this tenant answers is heard, and
nothing of it is kept here, logged or traced: a log line has the service, the request's name, a code and the time.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.local import tenancy

log = logging.getLogger("app.local.devices")

HOLD_S = 25.0                   # how long a question of the Mac waits for something to do
GONE_S = HOLD_S + 15            # without a question for this long, it is away
MAX_DEVICES, MAX_WAITING = 4, 16

AWAY, LATE, REFUSED, UNKNOWN = "device_away", "timeout", "device_refused", "outcome_unknown"
READY = "ready"


class LinkFailed(Exception):
    """Why there is no answer: a code, never words."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Device:
    id: str
    name: str                   # "MacBook Pro", as its maker calls it
    offers: dict[str, str]      # service -> its state there
    seen: float = 0.0
    asked: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(MAX_WAITING))
    waiting: dict[str, asyncio.Future] = field(default_factory=dict)


class DeviceLinks:
    def __init__(self, now=time.monotonic) -> None:
        self._now = now
        self._devices: dict[str | None, dict[str, Device]] = {}

    # ── the Mac's side ───────────────────────────────────────────────────────

    async def poll(self, device_id: str, name: str, offers: Mapping[str, str], answers: list[Mapping[str, Any]],
                   *, hold_s: float = HOLD_S) -> list[dict[str, Any]]:
        """Take the answers, then wait for something to do. An empty list: ask again."""
        mine = self._devices.setdefault(tenancy.current_tenant(), {})
        device = mine.get(device_id)
        if device is None:
            for old in sorted(mine.values(), key=lambda d: d.seen)[:max(0, len(mine) - MAX_DEVICES + 1)]:
                self._drop(mine, old)
            device = mine[device_id] = Device(device_id, name, dict(offers))
            log.info("devices: linked services=%s", ",".join(sorted(offers)) or "none")
        device.name, device.offers, device.seen = name, dict(offers), self._now()
        for answer in answers:
            waiting = device.waiting.pop(str(answer.get("id")), None)
            if waiting is not None and not waiting.done():
                waiting.set_result(answer)
        try:
            async with asyncio.timeout(hold_s):
                first = await device.asked.get()
        except TimeoutError:
            return []
        finally:
            device.seen = self._now()
        found = [first]
        while not device.asked.empty():
            found.append(device.asked.get_nowait())
        # A request whose caller has gone is not sent: a write nobody waits for must not happen.
        return [r for r in found if r["id"] in device.waiting]

    def leave(self, device_id: str) -> None:
        mine = self._devices.get(tenancy.current_tenant(), {})
        if (device := mine.get(device_id)) is not None:
            self._drop(mine, device)

    def _drop(self, mine: dict[str, Device], device: Device) -> None:
        mine.pop(device.id, None)
        for waiting in device.waiting.values():
            if not waiting.done():
                waiting.set_exception(LinkFailed(AWAY))

    # ── the engine's side ────────────────────────────────────────────────────

    def _with(self, service: str) -> Device | None:
        """The device that offers it, the one that can use it now before one that cannot."""
        near = [d for d in self._devices.get(tenancy.current_tenant(), {}).values()
                if service in d.offers and self._now() - d.seen < GONE_S]
        return max(near, key=lambda d: (d.offers[service] == READY, d.seen), default=None)

    def state(self, service: str) -> tuple[str, str | None]:
        """(its state there, or AWAY; the name of the device)."""
        device = self._with(service)
        return (device.offers[service], device.name) if device is not None else (AWAY, None)

    async def ask(self, service: str, op: str, args: Mapping[str, Any], *, writes: bool = False, within_s: float = 6.0) -> Any:
        device = self._with(service)
        if device is None:
            raise LinkFailed(AWAY)
        if device.offers[service] != READY:
            raise LinkFailed(device.offers[service])
        call_id, began = uuid.uuid4().hex, self._now()
        waiting = device.waiting[call_id] = asyncio.get_running_loop().create_future()
        code = "ok"
        try:
            device.asked.put_nowait({"id": call_id, "service": service, "op": op, "args": dict(args)})
            async with asyncio.timeout(within_s):
                answer = await waiting
            if answer.get("ok") is not True:
                code = answer.get("code") if isinstance(answer.get("code"), str) else REFUSED
                raise LinkFailed(code if code.replace("_", "").isalnum() and len(code) <= 40 else REFUSED)
            return answer.get("result")
        except asyncio.QueueFull:
            code = AWAY
            raise LinkFailed(AWAY) from None
        except TimeoutError:
            # It may have been done and the answer lost: a write is never claimed and never repeated.
            code = UNKNOWN if writes else LATE
            raise LinkFailed(code) from None
        finally:
            device.waiting.pop(call_id, None)
            log.info("devices: service=%s op=%s code=%s ms=%d", service, op, code, int((self._now() - began) * 1000))


def links_of(app) -> DeviceLinks:
    links = getattr(app.state, "device_links", None)
    if links is None:
        links = app.state.device_links = DeviceLinks()
    return links
