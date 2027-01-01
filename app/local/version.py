"""The engine's own version, read from the installed package: one source, never a string typed in two places."""

import re
from functools import cache
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def engine_version() -> str:
    try:
        return metadata.version("voxscribe-server")
    except metadata.PackageNotFoundError:
        return "unknown"


@cache
def commit() -> str | None:
    """The commit that this code runs from, read without starting a program. None when it was installed without one."""
    try:
        folder = ROOT / ".git"
        if folder.is_file():                                    # a worktree
            folder = Path(folder.read_text().partition("gitdir:")[2].strip())
        head = (folder / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head[:40]
        ref = head.partition(" ")[2]
        common = folder / "commondir"
        places = [folder, (folder / common.read_text().strip()).resolve()] if common.exists() else [folder]
        for place in places:
            if (place / ref).exists():
                return (place / ref).read_text().strip()[:40]
            packed = place / "packed-refs"
            if packed.exists() and (found := re.search(rf"^([0-9a-f]{{40}}) {re.escape(ref)}$", packed.read_text(), re.M)):
                return found[1]
    except OSError:
        pass
    return None
