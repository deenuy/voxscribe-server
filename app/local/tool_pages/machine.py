"""What the engine's computer is called by its maker, "Mac mini" for one."""
from __future__ import annotations

import asyncio
import json
import sys

UNKNOWN = "Your engine's computer"
_name: str | None = None


async def machine() -> str:
    """Asked of macOS once."""
    global _name
    if _name is None:
        _name = UNKNOWN
        if sys.platform == "darwin":
            try:
                async with asyncio.timeout(5):
                    ask = await asyncio.create_subprocess_exec("/usr/sbin/system_profiler", "-json", "SPHardwareDataType",
                                                               stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                    out, _ = await ask.communicate()
                _name = str(json.loads(out)["SPHardwareDataType"][0]["machine_name"])[:60]
            except (OSError, TimeoutError, ValueError, KeyError, IndexError):
                pass                # its name is a kindness, not a need
    return _name
