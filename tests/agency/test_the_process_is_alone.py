"""A real engine process of these tests finds nothing of the person at this Mac: it looks at the calendar by itself, so
its home, and with it the place of the calendar helper, is a folder of the test's."""
from __future__ import annotations

import os
import subprocess

from tests.agency.process import engine_process


def test_its_home_is_not_the_home_of_the_person_here(throwaway_schema, throwaway_data_dir):
    with engine_process(throwaway_schema, throwaway_data_dir) as engine:
        env = subprocess.run(["ps", "-E", "-ww", "-o", "command=", "-p", str(engine.proc.pid)], capture_output=True, text=True).stdout
        assert f"HOME={throwaway_data_dir}" in env and f"HOME={os.path.expanduser('~')} " not in env
