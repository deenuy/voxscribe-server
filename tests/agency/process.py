"""An engine as a program of its own, on the test database, that can be killed like a machine that lost power.

Pretend models, no microphone (no --wake), a free port on this machine, a data folder and a home of its own: the engine
looks at the calendar by itself, and it must not find the calendar helper of the person at this Mac. Nothing here reads or
stops an engine that the test did not start.
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

from tests.testdb import schema_url

READY_S = 90
ROOT = Path(__file__).resolve().parents[2]


class Process:
    def __init__(self, schema: str, data_dir: Path, *, providers: str = "fake", env: dict | None = None,
                 home: Path | None = None) -> None:
        keep = {k: v for k, v in os.environ.items() if not k.startswith("VOXSCRIBE_")}
        # An address nobody answers at: a test must not ask the model server of the person at this Mac.
        keep |= {"HOME": str(home or data_dir), "OLLAMA_HOST": "http://127.0.0.1:9", "VOXSCRIBE_KEYCHAIN_PATH": str(data_dir / "none.keychain")}
        self.log = data_dir / "engine.log"
        self._err = self.log.open("ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-c", "from app.local.engine import run; run()", "--port", "0", "--providers", providers,
             "--no-auth", "--database-url", schema_url(schema), "--data-dir", str(data_dir)],
            stdout=subprocess.PIPE, stderr=self._err, text=True, cwd=data_dir,      # no .env of this checkout
            env=keep | {"PYTHONPATH": str(ROOT)} | (env or {}))
        late = threading.Timer(READY_S, self.proc.kill)
        late.start()
        try:
            line = self.proc.stdout.readline()
        finally:
            late.cancel()
        assert line, f"the engine did not start: {self.log.read_text()[-600:]}"
        self.url = f"http://127.0.0.1:{json.loads(line)['port']}"

    def kill(self) -> None:
        """At once, with nothing tidied up."""
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(10)
        self.proc.stdout.close()
        self._err.close()


@contextlib.contextmanager
def engine_process(schema: str, data_dir: Path, **options):
    process = Process(schema, data_dir, **options)
    try:
        yield process
    finally:
        with contextlib.suppress(Exception):
            process.kill()
