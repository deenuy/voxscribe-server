"""The lines of this computer, in a file of its own before they go anywhere: a drop of the network also cuts the way to the database."""
from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path

log = logging.getLogger("app.local.health")

MOST = 20_000                   # lines that wait: about a week with nobody to take them


class Diary:
    """Written and read by one task of one process."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._count: int | None = None

    def add(self, line: dict) -> None:
        with contextlib.suppress(OSError):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, separators=(",", ":")) + "\n")
            self._count = self.count + 1
            if self._count > MOST:
                self._keep(self._lines()[-(MOST * 9 // 10):])
                log.warning("health: lines that nobody took were dropped")

    @property
    def count(self) -> int:
        if self._count is None:
            self._count = len(self._lines())
        return self._count

    def first(self, most: int) -> list[dict]:
        """The oldest lines. One that was cut off by a stop is left out."""
        found = []
        for text in self._lines()[:most]:
            with contextlib.suppress(ValueError):
                if isinstance(line := json.loads(text), dict):
                    found.append(line)
        return found

    def taken(self, count: int) -> None:
        """So many of the oldest are in the database now."""
        self._keep(self._lines()[count:])

    def _lines(self) -> list[str]:
        try:
            return self._path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []

    def _keep(self, lines: list[str]) -> None:
        with contextlib.suppress(OSError):
            new = self._path.with_suffix(".new")
            new.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
            new.replace(self._path)
            self._count = len(lines)
