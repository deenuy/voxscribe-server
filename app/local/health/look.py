"""What this computer says of itself. Each function gives None for what it cannot know, and none of them raises. They take time: call them in a thread.

Nothing needs a right that somebody has to give. The access point is not told to a program without the right to know where the computer is, so it stays
empty then, and a change of it shows as a change of channel or address.
"""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

OUTSIDE = ("1.1.1.1", 443)      # a public address that answers anybody. It is told nothing: the connection is opened and closed
ROUTER_PORTS = (53, 80, 443)
WAIT_S = 1.5
WIFI, CABLE, OTHER = "wifi", "cable", "other"
_MAC = sys.platform == "darwin"


def tell(*command: str, wait_s: float = 3.0) -> str:
    """What a program of this computer prints, or ""."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=wait_s).stdout  # noqa: S603 - fixed words, no shell
    except (OSError, subprocess.SubprocessError):
        return ""


class Salt:
    """Digests that only this computer can compare."""

    def __init__(self, path: Path) -> None:
        self._path, self._key = path, b""

    def of(self, name: str | None) -> str | None:
        if not name:
            return None
        if not self._key:
            try:
                self._key = self._path.read_bytes()
            except OSError:
                self._key = b""
            if len(self._key) != 16:
                self._key = secrets.token_bytes(16)
                with contextlib.suppress(OSError):
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    self._path.write_bytes(self._key)
        return hashlib.blake2b(name.encode(), key=self._key, digest_size=4).hexdigest()


# ── the network ──────────────────────────────────────────────────────────────


def address() -> str | None:
    """This computer's own address on the way to the internet. Nothing is sent: a datagram socket only looks up the way. None: there is no way."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(OUTSIDE)
            return s.getsockname()[0]
    except OSError:
        return None


def route() -> tuple[str | None, str | None]:
    """(the router, the name of the link that leads to it)."""
    said = tell("/sbin/route", "-n", "get", "default") if _MAC else ""
    gateway, link = re.search(r"gateway: (\S+)", said), re.search(r"interface: (\S+)", said)
    return gateway[1] if gateway else None, link[1] if link else None


def answers(host: str, *ports: int, wait_s: float = WAIT_S) -> bool:
    """Whether somebody is there. One who refuses the connection is."""
    for port in ports:
        try:
            with socket.create_connection((host, port), timeout=wait_s):
                return True
        except ConnectionRefusedError:
            return True
        except OSError:
            continue
    return False


def there_and_back(host: str, port: int, wait_s: float = WAIT_S) -> float | None:
    """Milliseconds to open a connection: once there and back. The name is looked up before the clock starts."""
    try:
        family, kind, proto, _, where = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
        with socket.socket(family, kind, proto) as s:
            s.settimeout(wait_s)
            began = time.perf_counter()
            s.connect(where)
            return round((time.perf_counter() - began) * 1000, 1)
    except (OSError, IndexError):
        return None


class _Objc:
    """Just enough of the system's own language to ask it for the signal."""

    def __init__(self) -> None:
        ctypes.CDLL("/System/Library/Frameworks/CoreWLAN.framework/CoreWLAN")
        self._lib = lib = ctypes.CDLL("/usr/lib/libobjc.dylib")
        lib.objc_getClass.restype = lib.sel_registerName.restype = lib.objc_autoreleasePoolPush.restype = ctypes.c_void_p
        lib.objc_getClass.argtypes = lib.sel_registerName.argtypes = [ctypes.c_char_p]
        lib.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]

    def ask(self, whom, what: bytes, gives=ctypes.c_void_p):
        send = ctypes.cast(self._lib.objc_msgSend, ctypes.CFUNCTYPE(gives, ctypes.c_void_p, ctypes.c_void_p))
        return send(whom, self._lib.sel_registerName(what)) if whom else None

    def wifi(self) -> dict:
        pool = self._lib.objc_autoreleasePoolPush()
        try:
            link = self.ask(self.ask(self._lib.objc_getClass(b"CWWiFiClient"), b"sharedWiFiClient"), b"interface")
            name, point = self.ask(self.ask(link, b"interfaceName"), b"UTF8String", ctypes.c_char_p), self.ask(self.ask(link, b"bssid"), b"UTF8String", ctypes.c_char_p)
            return {"name": name.decode() if name else None, "signal": self.ask(link, b"rssiValue", ctypes.c_long) or None,
                    "channel": self.ask(self.ask(link, b"wlanChannel"), b"channelNumber", ctypes.c_long) or None, "point": point.decode() if point else None}
        finally:
            self._lib.objc_autoreleasePoolPop(pool)


_objc: _Objc | None = None


def wifi() -> dict:
    """{name, signal, channel, point}, each None when it is not known."""
    global _objc
    empty = {"name": None, "signal": None, "channel": None, "point": None}
    if not _MAC:
        return empty
    try:
        _objc = _objc or _Objc()
        return empty | _objc.wifi()
    except (OSError, AttributeError, ValueError):
        return empty


def kind_of(link: str | None, wireless: str | None) -> str | None:
    if link is None:
        return None
    return WIFI if link == wireless else CABLE if re.fullmatch(r"(?:en|eth|bridge)\d+", link) else OTHER


# ── the load ─────────────────────────────────────────────────────────────────


class Processor:
    """How busy it was since it was asked before, in percent."""

    def __init__(self) -> None:
        self._before: tuple[int, int] | None = None

    def busy(self) -> float | None:
        if not _MAC:
            return None
        try:
            lib = ctypes.CDLL("/usr/lib/libSystem.dylib")
            lib.mach_host_self.restype = ctypes.c_uint
            ticks, size = (ctypes.c_uint * 4)(), ctypes.c_uint(4)
            if lib.host_statistics(lib.mach_host_self(), 3, ticks, ctypes.byref(size)) != 0:
                return None
        except (OSError, AttributeError):
            return None
        user, system, idle, nice = ticks
        now, before = (user + system + nice, idle), self._before
        self._before = now
        if before is None:
            return None
        busy, rest = (now[0] - before[0]) % 2**32, (now[1] - before[1]) % 2**32      # the counters go round
        return round(100 * busy / (busy + rest), 1) if busy + rest else None


def graphics() -> float | None:
    found = re.search(r'"Device Utilization %"=(\d+)', tell("/usr/sbin/ioreg", "-r", "-d", "1", "-c", "IOAccelerator") if _MAC else "")
    return float(found[1]) if found else None


def memory() -> tuple[int | None, int | None]:
    """(what is in use, what was put on the disk), in MB. In use as the Activity Monitor counts it: without the files that are only kept near."""
    if not _MAC:
        return None, None
    said = tell("/usr/bin/vm_stat")
    page = re.search(r"page size of (\d+)", said)
    counted = {name: int(n) for name, n in re.findall(r'"?([\w -]+)"?:\s+(\d+)\.', said)}
    swap = re.search(r"used = ([\d.]+)M", tell("/usr/sbin/sysctl", "vm.swapusage"))
    used = None
    if page and "Anonymous pages" in counted:
        used = (counted["Anonymous pages"] - counted.get("Pages purgeable", 0) + counted.get("Pages wired down", 0) + counted.get("Pages occupied by compressor", 0)) * int(page[1]) >> 20
    return used, round(float(swap[1])) if swap else None


def device_kind(name: str) -> str:
    """Of a microphone or a loudspeaker, by its name, which is not kept."""
    for kind, known in (("bluetooth", r"airpods|bluetooth|beats|buds|headset|hands-?free"), ("virtual", r"blackhole|loopback|aggregate|virtual|zoom|teams"), ("built-in", r"macbook|imac|mac mini|built-?in"),
                        ("usb", r"usb|yeti|scarlett|rode|podcast")):
        if re.search(known, name, re.IGNORECASE):
            return kind
    return "other"
