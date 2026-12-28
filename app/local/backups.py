"""When the engine's data was last backed up (VOX-PLT-016 item 6). The backup job itself runs outside
the engine and leaves two small files in its folder; the engine only reads when they were written:

  last-good   "<time> <name>" of the last backup that was restored and compared
  last-copy   the same for the encrypted copy on a second machine
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

OFF, OK, LATE = "off", "ok", "late"
LATE_AFTER = timedelta(hours=48)


@dataclass(frozen=True)
class BackupStatus:
    state: str                          # off: this engine is told of no backups
    last_good_at: datetime | None = None
    last_copy_at: datetime | None = None


def _time(file: Path) -> datetime | None:
    try:
        at = datetime.fromisoformat(file.read_text(encoding="utf-8").split()[0])
        return at if at.tzinfo else None
    except (OSError, ValueError, IndexError):
        return None


def status(folder: str, now: datetime | None = None) -> BackupStatus:
    if not folder:
        return BackupStatus(OFF)
    good, copy = _time(Path(folder) / "last-good"), _time(Path(folder) / "last-copy")
    late = good is None or (now or datetime.now(UTC)) - good > LATE_AFTER
    return BackupStatus(LATE if late else OK, good, copy)
