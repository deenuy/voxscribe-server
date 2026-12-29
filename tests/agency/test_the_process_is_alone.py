"""A real engine process of these tests finds nothing of the person at this Mac: it looks at the calendar by itself, so
its home, and with it the place of the calendar helper, is a folder of the test's."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.agency.process import engine_process


def _environment(pid: int) -> str:
    linux = Path(f"/proc/{pid}/environ")
    if linux.exists():
        return linux.read_bytes().replace(b"\0", b" ").decode()
    return subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout


def test_its_home_is_not_the_home_of_the_person_here(throwaway_schema, throwaway_data_dir):
    with engine_process(throwaway_schema, throwaway_data_dir) as engine:
        env = _environment(engine.proc.pid)
        assert f"HOME={throwaway_data_dir}" in env and f"HOME={os.path.expanduser('~')} " not in env
