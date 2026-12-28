"""The calendar helper's own code (helper/, VOX-TLS-017, PL88), where there is a Swift compiler: its checks,
and this engine's client against its real socket server. The program built here serves made-up entries and does
not link EventKit, so it cannot read a calendar or ask for permission."""
from __future__ import annotations

import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from app.local.tools import apple, builtin
from app.local.tools.runtime import ToolFailed
from tests.voice.unit.tool_fakes import ToolPool, make_app

THE_HELPERS_FOLDER = apple.FOLDER        # conftest.py points it elsewhere while a test runs
HELPER = Path(__file__).resolve().parent.parent / "helper"
needs_swift = pytest.mark.skipif(sys.platform != "darwin" or shutil.which("swiftc") is None,
                                 reason="needs a Mac with Apple's Command Line Tools")


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    out = tmp_path_factory.mktemp("helper") / "helper-tests"
    sources = [str(p) for p in (*sorted((HELPER / "Core").glob("*.swift")), HELPER / "Tests" / "main.swift")]
    subprocess.run(["swiftc", "-swift-version", "5", *sources, "-o", str(out)], check=True, timeout=600)
    return out


@pytest.fixture
def served(program):
    folder = Path(tempfile.mkdtemp(prefix="vxs", dir="/tmp"))
    process = subprocess.Popen([str(program), "serve", str(folder / "h")], stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "serving"
    yield folder / "h", process
    process.terminate()
    process.wait(10)
    process.stdout.close()
    shutil.rmtree(folder)


@needs_swift
def test_the_helpers_own_checks(program):
    done = subprocess.run([str(program)], capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.strip()) == (0, "ok")


@needs_swift
async def test_the_engine_and_the_helper_understand_each_other(served):
    folder, _ = served
    app = make_app(ToolPool(), vox_timezone="America/Toronto")
    app.state.apple_helper_dir = folder
    assert await apple.problem(app, "calendar", "reminders") is None
    day = {"start": "2026-12-28T05:00:00+00:00", "end": "2026-12-30T05:00:00+00:00"}
    found = await apple.executor(app, builtin.APPLE_EVENTS)(day)
    assert [(e.title, e.all_day) for e in found.items] == [("Dentist", False), ("Lunch with Sam", False),
                                                           ("Holiday", True)]
    assert [r.title for r in (await apple.executor(app, builtin.APPLE_REMINDERS)({})).items] == ["Post", "Milk"]
    new = {"title": "Trip", "start": "2026-12-30", "end": "2027-01-02", "when": "x", "time_zone": "America/Toronto"}
    first, again, other = [await apple.executor(app, builtin.APPLE_CREATE_EVENT, key=k * 32)(new) for k in "aab"]
    assert first == again != other
    timed = {**new, "start": "2026-12-28T15:00:00.5+00:00", "end": "2026-12-28T16:00:00+00:00"}
    assert (await apple.executor(app, builtin.APPLE_CREATE_EVENT, key="c" * 32)(timed)).ref
    due = {"title": "Milk", "due": "2026-12-28T15:00:00+00:00", "when": "x", "time_zone": "UTC"}
    assert (await apple.executor(app, builtin.APPLE_CREATE_REMINDER, key="d" * 32)(due)).ref
    with pytest.raises(ToolFailed) as err:
        await apple.request("events", {"start": "2026-01-01T00:00:00Z", "end": "2026-12-01T00:00:00Z"}, folder=folder)
    assert err.value.code == "window_too_wide"


@needs_swift
async def test_the_helper_keeps_its_folder_to_itself_and_refuses_strangers(served, monkeypatch):
    folder, process = served
    assert os.stat(folder).st_mode & 0o777 == 0o700
    assert all(os.stat(folder / n).st_mode & 0o077 == 0 for n in ("token", "socket", "lock"))
    monkeypatch.setattr(apple, "_token", lambda _folder: "wrong")
    with pytest.raises(ToolFailed) as err:
        await apple.status(folder)
    assert err.value.code == apple.UNTRUSTED
    with socket.socket(socket.AF_UNIX) as client:            # more than a request may be, and no end of line
        client.connect(str(folder / "socket"))
        client.settimeout(5)
        client.sendall(b"x" * 20_000)
        assert b'"error":"too_large"' in client.recv(1000)
    log = [process.stdout.readline().strip() for _ in range(3)]
    assert log == ["op=unread code=unauthorized count=0"] * 2 + ["op=unread code=too_large count=0"]


@needs_swift
async def test_one_copy_serves_and_a_restart_changes_the_token(program, served):
    folder, process = served
    second = subprocess.run([str(program), "serve", str(folder)], capture_output=True, text=True, timeout=20)
    assert second.returncode == 1 and "alreadyRunning" in second.stdout
    before = apple._token(folder)
    process.kill()
    process.wait(10)
    with pytest.raises(ToolFailed) as err:
        await apple.status(folder)
    assert err.value.code == apple.ABSENT
    again = subprocess.Popen([str(program), "serve", str(folder)], stdout=subprocess.PIPE, text=True)
    try:
        assert again.stdout.readline().strip() == "serving" and apple._token(folder) != before
        assert (await apple.status(folder))["calendar"] == "granted"
    finally:
        again.kill()
        again.wait(10)
        again.stdout.close()


def test_the_app_says_why_it_asks_and_has_no_dock_icon():
    info = plistlib.loads((HELPER / "App" / "Info.plist").read_bytes())
    assert info["LSUIElement"] is True and info["CFBundleIdentifier"] == "com.voxscribe.calendar-helper"
    for name in ("NSCalendarsFullAccessUsageDescription", "NSRemindersFullAccessUsageDescription"):
        assert len(info[name]) > 40


def test_only_the_button_asks_and_nothing_is_changed_or_deleted():
    code = {p.name: p.read_text() for d in ("Core", "App") for p in (HELPER / d).glob("*.swift")}
    assert code["main.swift"].count("store.ask(") == 2 and "@objc private func pressed" in code["main.swift"]
    assert [n for n, text in code.items() if "requestFullAccess" in text] == ["EventKitStore.swift"]
    whole = "\n".join(code.values())
    assert not re.search(r"\.remove\(|removeCalendar|removeReminder|\.notes|requestAccess", whole)


def test_both_sides_agree_on_where_and_how_much():
    app = (HELPER / "App" / "main.swift").read_text()
    wire = (HELPER / "Core" / "Wire.swift").read_text()
    assert str(THE_HELPERS_FOLDER.relative_to(Path.home())) in app
    assert f"items = {apple.MAX_ITEMS} " in wire and f"title = {apple.MAX_TITLE} " in wire
    assert f"protocolVersion = {apple.PROTOCOL}\n" in wire
