"""The two timetables and which mood an hour has.

A timetable is a list of blocks, each with the minute of the day it begins at and its mood. A block lasts until the next one
begins, and the last one until the first, over midnight. So blocks never overlap and no minute is without one.
Weekends begin two hours later and have Curious where a weekday has work.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

DAY = 1440
MOST_BLOCKS = 12


@dataclass(frozen=True)
class Block:
    start: int              # minute of the day
    mood: str


def _t(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 60 + int(m)


WEEKDAY = tuple(Block(_t(at), mood) for at, mood in (
    ("07:00", "fresh"), ("09:00", "focus"), ("12:00", "recharge"), ("13:30", "steady"), ("17:30", "unwind"), ("20:30", "charm"), ("23:30", "winddown")))
WEEKEND = tuple(Block(_t(at), mood) for at, mood in (
    ("01:30", "winddown"), ("09:00", "fresh"), ("11:00", "curious"), ("14:00", "recharge"), ("15:30", "curious"), ("19:30", "unwind"), ("22:30", "charm")))


def is_weekend(local: datetime) -> bool:
    return local.weekday() >= 5


def cleaned(blocks, known: set[str]) -> tuple[Block, ...] | None:
    """A timetable as it was sent or stored: sorted, one block for a minute, known moods only. None when it is no timetable."""
    seen: dict[int, str] = {}
    if not isinstance(blocks, (list, tuple)) or not 1 <= len(blocks) <= MOST_BLOCKS:
        return None
    for b in blocks:
        start, mood = (b.get("start"), b.get("mood")) if isinstance(b, dict) else (getattr(b, "start", None), getattr(b, "mood", None))
        if isinstance(start, str) and len(start) == 5 and start[2] == ":" and start.replace(":", "").isdigit():
            start = _t(start)
        if not isinstance(start, int) or isinstance(start, bool) or not 0 <= start < DAY or mood not in known or start in seen:
            return None
        seen[start] = mood
    return tuple(Block(start, seen[start]) for start in sorted(seen))


def at(blocks: tuple[Block, ...], local: datetime) -> tuple[Block, datetime]:
    """(the block of this moment, when it ends)."""
    minute = local.hour * 60 + local.minute
    index = max((i for i, b in enumerate(blocks) if b.start <= minute), default=len(blocks) - 1)     # before the first: the last, from yesterday
    nxt = blocks[(index + 1) % len(blocks)].start
    ends = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=nxt)
    if ends <= local:
        ends += timedelta(days=1)
    return blocks[index], ends


def as_json(blocks: tuple[Block, ...]) -> list[dict]:
    return [{"start": f"{b.start // 60:02d}:{b.start % 60:02d}", "mood": b.mood} for b in blocks]
