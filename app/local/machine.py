"""What the engine's computer is called by its maker, "Mac mini" for one."""
from __future__ import annotations

import asyncio
import json
import sys
from typing import Literal

UNKNOWN = "Your engine's computer"
Kind = Literal["mac-mini", "mac-studio", "mac-pro", "macbook", "imac", "computer"]
_name: str | None = None


async def machine() -> str:
    """Asked of macOS once."""
    global _name
    if _name is None:
        name = UNKNOWN
        if sys.platform == "darwin":
            try:
                async with asyncio.timeout(5):
                    ask = await asyncio.create_subprocess_exec("/usr/sbin/system_profiler", "-json", "SPHardwareDataType",
                                                               stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                    out, _ = await ask.communicate()
                name = str(json.loads(out)["SPHardwareDataType"][0]["machine_name"])[:60]
            except (OSError, TimeoutError, ValueError, KeyError, IndexError):
                pass                # its name is a kindness, not a need
        _name = name
    return _name


def kind(name: str) -> Kind:
    """Which picture fits the computer. A maker's name that is not known here is a plain computer."""
    word = name.lower().replace(" ", "-")
    if word.startswith("macbook"):
        return "macbook"
    return word if word in ("mac-mini", "mac-studio", "mac-pro", "imac") else "computer"
