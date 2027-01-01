"""What the script for a real cut of the Wi-Fi reads and decides. Nothing is switched here."""
from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("wifi_off", Path(__file__).resolve().parents[2] / "scripts/eval/wifi_off.py")
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
CUT = datetime(2026, 5, 4, 8, 20, tzinfo=UTC)


def row(after_s: float | None, same: str = "a") -> dict:
    return {"at": CUT.isoformat(), "end": (CUT + timedelta(seconds=after_s)).isoformat() if after_s is not None else None, "same": same}


def test_it_finds_the_wifi_and_the_way_out():
    assert w.wifi("Hardware Port: Ethernet\nDevice: en0\n\nHardware Port: Wi-Fi\nDevice: en1\nEthernet Address: x\n") == "en1"
    assert w.wifi("Hardware Port: Ethernet\nDevice: en0\n") is None
    assert w.way("   route to: default\n  interface: en1\n") == "en1" and w.way("not in table") is None


@pytest.mark.parametrize(("rows", "passed"), [
    ([row(13.2)], True), ([row(16.0)], False), ([row(None)], False), ([], False),
    ([row(12.0), row(13.0)], False),                # the same question run twice
    ([row(12.0), row(13.0, "b")], False)])          # somebody asked something else meanwhile: it says nothing certain
def test_it_passes_only_one_run_with_an_answer_in_time(rows, passed):
    assert w.verdict(rows, CUT)["passed"] is passed


def test_without_a_yes_nothing_is_switched(monkeypatch, capsys):
    asked = []

    def run(*args):
        asked.append(args)
        return "Hardware Port: Wi-Fi\nDevice: en1\n  interface: en1\n"
    monkeypatch.setattr(w, "run", run)
    monkeypatch.setattr(w.subprocess, "Popen", lambda *_a, **_k: pytest.fail("a process was started"))
    monkeypatch.setattr(w.sys, "argv", ["wifi_off.py", "chat", "--when", "before"])
    assert w.main() == 0 and "nothing was done" in capsys.readouterr().out
    assert all("off" not in a for a in asked)
