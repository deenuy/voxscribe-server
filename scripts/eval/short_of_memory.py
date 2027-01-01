"""Whether the computer that speaks has the memory for a test, looked at before a run begins. macOS only; anywhere else nothing is said.

A run on a computer that has none left tests the computer and not Vox. But it is the computer that Vox has to live on, so a run is not made
impossible: `runner.py start --memory-short` begins it all the same, and run.json says what was found. The rules for breaks stay as they are.
"""
from __future__ import annotations

import re
import subprocess
import sys

SHORT, VERY_SHORT = 2, 4        # the system's own levels (kern.memorystatus_vm_pressure_level); 1 is fine
OUT_MOST = 0.5                  # of the voice client may be swapped out


def _said(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read(pressure: str, swap: str, footprint: str) -> dict:
    """The numbers out of what sysctl and footprint print."""
    seen: dict = {}
    if pressure.strip().isdigit():
        seen["pressure"] = int(pressure)
    for name in ("total", "used"):
        if m := re.search(rf"\b{name} = ([\d.]+)M", swap):
            seen[f"swap_{name}_mb"] = round(float(m[1]))
    if m := re.search(r"Footprint: ([\d.]+) (KB|MB|GB)", footprint):
        seen["client_mb"] = round(_mb(m[1], m[2]))
        seen["client_out_mb"] = round(sum(_mb(n, unit) for n, unit in re.findall(r"^ *[\d.]+ \w+ +([\d.]+) (KB|MB|GB) (?!.*\bTOTAL\b)", footprint, re.M)))
    return seen


def _mb(number: str, unit: str) -> float:
    return float(number) * {"KB": 1 / 1024, "MB": 1, "GB": 1024}[unit]


def look(client: str = "voxscribe-voice-client") -> dict:
    if sys.platform != "darwin":
        return {}
    pid = next(iter(_said("pgrep", "-f", client).split()), "")
    return read(_said("sysctl", "-n", "kern.memorystatus_vm_pressure_level"), _said("sysctl", "-n", "vm.swapusage"), _said("footprint", "--swapped", pid) if pid else "")


def short(seen: dict) -> str:
    """Why a run would test the computer and not Vox, or empty."""
    level, held, out = seen.get("pressure", 1), seen.get("client_mb", 0), seen.get("client_out_mb", 0)
    swap = f", swap {seen['swap_used_mb']} of {seen['swap_total_mb']} MB" if "swap_used_mb" in seen and "swap_total_mb" in seen else ""
    if level >= SHORT:
        return f"the system says that memory is {'very ' if level >= VERY_SHORT else ''}short (level {level}){swap}"
    if held and out > OUT_MOST * held:
        return f"{out} of {held} MB of the voice client are swapped out{swap}"
    return ""
