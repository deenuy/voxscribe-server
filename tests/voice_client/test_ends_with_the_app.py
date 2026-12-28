"""The microphone never outlives the app (VOX-WAK-013). Real processes, a client that hangs while it
stops, and no audio: the fault was a voice client still running after the app had quit."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

LIMIT_S = 2.0
SLACK_S = 1.0            # a busy test machine
ROOT = Path(__file__).resolve().parents[2]

# The client as the app starts it, except that stopping it blocks the event loop for good.
CLIENT = """
import asyncio, os, sys, time
from app.local.voice_client import client, main

class Stuck:
    def __init__(self, *a, **k): pass
    async def start(self): os.write(3, b"up")
    async def stop(self): time.sleep(600)
    async def command(self, name, args): return {}

client.VoiceClient = Stuck
from app.local.voice_client.link import read_address
asyncio.run(main.serve(read_address(os.environ), main.AppPipe(1)))
"""
# An app that starts the client, tells its number, and lives on. The write end of the client's stdin is
# also held by another process, so that only the app's death can tell the client.
APP = """
import os, subprocess, sys, time
r, w = os.pipe(); os.set_inheritable(w, True)
subprocess.Popen(["sleep", "30"], pass_fds=(w,), stdout=subprocess.DEVNULL)
p = subprocess.Popen([sys.executable, "-c", os.environ["CLIENT"]], stdin=r, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, pass_fds=(3,))
print(p.pid, flush=True); time.sleep(600)
"""


def _env():
    return os.environ | {"VOXSCRIBE_ENGINE_URL": "http://127.0.0.1:9", "VOXSCRIBE_ENGINE_TOKEN": "t",
                         "CLIENT": CLIENT, "PYTHONPATH": str(ROOT)}


@pytest.fixture
def up():
    """File descriptor 3 of the child: it writes there once it has started."""
    read, write = os.pipe()
    keep = os.dup(3) if _open(3) else None
    os.dup2(write, 3)
    os.set_inheritable(3, True)
    os.close(write)
    yield lambda: os.read(read, 2)
    os.close(3)
    if keep is not None:
        os.dup2(keep, 3)
        os.close(keep)
    os.close(read)


def _open(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return False
    return True


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _ended_within(pid: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("how", ["the app closes the pipe", "a request to end"])
def test_a_client_that_hangs_while_stopping_is_still_gone_in_time(up, how):
    proc = subprocess.Popen([sys.executable, "-c", CLIENT], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            env=_env(), pass_fds=(3,))
    try:
        assert up() == b"up"
        asked = time.monotonic()
        proc.stdin.close() if how.startswith("the app") else proc.send_signal(signal.SIGTERM)
        proc.wait(LIMIT_S + SLACK_S)
        assert time.monotonic() - asked < LIMIT_S + SLACK_S
    finally:
        proc.kill()


def test_a_killed_app_takes_the_client_with_it_even_when_the_pipe_stays_open(up):
    app = subprocess.Popen([sys.executable, "-c", APP], stdout=subprocess.PIPE, env=_env(), pass_fds=(3,))
    client = int(app.stdout.readline())
    try:
        assert up() == b"up"
        app.kill()                                   # as in a crash or a forced quit
        app.wait()
        assert _ended_within(client, LIMIT_S + SLACK_S)
    finally:
        if _alive(client):
            os.kill(client, signal.SIGKILL)
        app.stdout.close()
