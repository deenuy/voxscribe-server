"""The memory of the voice's model on a Mac that also runs everything else the person has open.

A model that lies still is pushed out of memory as soon as something else wants the room, and a Mac with 18 GB wants it all the time. The
next answer then waits until it is read back from disk: seconds of silence with the words ready.

    wire(gb)       MLX keeps up to so much of this process's model in memory, out of reach of the system's swapping. macOS 15 and later
    share()        what this process holds and how much of that is not in memory, in MB. Numbers alone
    pressure()     the system's own word on its memory: 1 fine, 2 short, 4 very short

None of them raises: a voice that cannot be held or measured still speaks. Anywhere but on a Mac the answer is 0 or None.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from typing import NamedTuple

log = logging.getLogger("app.local.tts")
MB = 1024 ** 2
MOST = 0.5                      # of what the system recommends for the GPU at most: the rest is for the person's other programs
_TASK_VM_INFO = 22
_U64, _I64 = ctypes.c_uint64, ctypes.c_int64


class Share(NamedTuple):
    held: int                   # all that the system counts for this process
    out: int                    # ... of which compressed or on disk
    model: int                  # what of it belongs to the GPU, which is the model
    model_out: int


class _VmInfo(ctypes.Structure):
    """task_vm_info of mach/task_info.h, up to its third revision."""

    _fields_ = [("virtual_size", _U64), ("region_count", ctypes.c_int32), ("page_size", ctypes.c_int32),
                *((name, _U64) for name in ("resident", "resident_peak", "device", "device_peak", "internal", "internal_peak", "external", "external_peak",
                                            "reusable", "reusable_peak", "volatile_pmap", "volatile_resident", "volatile_virtual", "compressed",
                                            "compressed_peak", "compressed_lifetime", "footprint", "min_address", "max_address")),
                *((name, _I64) for name in ("footprint_peak", "nonvolatile", "nonvolatile_out", "volatile", "volatile_out", "network", "network_out",
                                            "network_volatile", "network_volatile_out", "media", "media_out", "media_other", "media_other_out",
                                            "graphics", "graphics_out", "graphics_other", "graphics_other_out", "neural", "neural_out", "neural_other",
                                            "neural_other_out"))]


def share() -> Share | None:
    if sys.platform != "darwin":
        return None
    try:
        lib, info = ctypes.CDLL(None), _VmInfo()
        count = ctypes.c_uint32(ctypes.sizeof(_VmInfo) // 4)
        me = ctypes.c_uint32.in_dll(lib, "mach_task_self_")
        if lib.task_info(me, _TASK_VM_INFO, ctypes.byref(info), ctypes.byref(count)) != 0:
            return None
        return Share(info.footprint // MB, (info.compressed + max(0, info.graphics_out)) // MB, max(0, info.graphics) // MB, max(0, info.graphics_out) // MB)
    except (OSError, ValueError, AttributeError):
        return None


def pressure() -> int | None:
    if sys.platform != "darwin":
        return None
    try:
        level, size = ctypes.c_int(), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        failed = ctypes.CDLL(None).sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(level), ctypes.byref(size), None, 0)
        return None if failed else level.value
    except (OSError, ValueError, AttributeError):
        return None


def wire(gb: float) -> int:
    """How many MB MLX may hold in memory from now on. 0: nothing is held, and the voice goes on as without it."""
    if gb <= 0:
        return 0
    try:
        import mlx.core as mx

        info = (getattr(mx, "device_info", None) or mx.metal.device_info)()
        limit = min(int(gb * 1024 * MB), int(MOST * info["max_recommended_working_set_size"]))
        mx.set_wired_limit(limit)
    except Exception as exc:  # noqa: BLE001 - an older system or MLX: the voice speaks as before
        log.warning("tts: the voice's model is not held in memory: %s", type(exc).__name__)
        return 0
    log.info("tts: up to %d MB of the voice's model are held in memory", limit // MB)
    return limit // MB
