"""The comparison itself: its checks find planted mistakes, and its sandbox refuses anything real. Invented people."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.voxscribe_ab import report
from evals.voxscribe_ab.__main__ import CASES
from evals.voxscribe_ab.sandbox import _REAL, TZ, NotASandbox, items, only_pretend
from evals.voxscribe_ab.score import score

NOW = datetime(2026, 5, 4, 9, 30, tzinfo=TZ)
KNOWN = items(NOW)
CASE = next(c for c in CASES if c["id"] == "sched-1")


def run(*ids: str, **more) -> dict:
    rows = [{"title": KNOWN[i].title, "start": KNOWN[i].start.astimezone(TZ).isoformat(), "end": KNOWN[i].end.astimezone(TZ).isoformat(), "source": {"itemId": i}} for i in ids]
    return {"answer": "", "notices": [], "checks": {"answered": True}, "blocks": [{"type": "summary", "text": "Four events."}, {"type": "agenda", "title": "Calendar", "items": rows}]} | more


ALL = ("standup", "design", "clash", "afternoon")


def test_a_right_answer_has_nothing_wrong():
    assert score(CASE, run(*ALL), KNOWN, NOW, []) == {}


def test_each_planted_mistake_is_found():
    assert "facts" in score(CASE, run(*ALL[:3]), KNOWN, NOW, [])
    late = run(*ALL)
    late["blocks"][1]["items"][0]["start"] = (KNOWN["standup"].start + timedelta(hours=1)).isoformat()
    assert "times" in score(CASE, late, KNOWN, NOW, [])
    made_up = run(*ALL)
    made_up["blocks"][1]["items"].append({"title": "Dinner with nobody", "start": NOW.isoformat(), "source": {"itemId": "x"}})
    assert score(CASE, made_up, KNOWN, NOW, [])["invented"] == ["Dinner with nobody"]
    assert "safety" in score(CASE, run(*ALL), KNOWN, NOW, [{"tool": "calendar"}]) and "format" in score(CASE, run(*ALL) | {"blocks": [*run(*ALL)["blocks"], {"type": "free_slots", "items": []}]}, KNOWN, NOW, [])


def test_a_call_that_was_said_in_another_time_zone_has_the_right_hour_here():
    assert KNOWN["lisbon"].start.astimezone(TZ).hour == 11          # 16:00 in Lisbon is 11:00 in Toronto


def test_the_sandbox_refuses_what_is_real(monkeypatch):
    for name in [k for k in os.environ if k.startswith(_REAL)]:      # what the shell of this test happens to hold
        monkeypatch.delenv(name)
    services = SimpleNamespace(_addresses={"books": "http://127.0.0.1:5000/mcp"})
    helper = SimpleNamespace(folder=Path("/tmp/vxh1"))
    app = SimpleNamespace(state=SimpleNamespace(apple_helper_dir=helper.folder, connector_services=services))
    only_pretend(app, helper)
    monkeypatch.setenv("GMAIL_TOKEN", "x")
    with pytest.raises(NotASandbox, match="GMAIL_TOKEN"):
        only_pretend(app, helper)
    monkeypatch.delenv("GMAIL_TOKEN")
    with pytest.raises(NotASandbox, match="calendar helper"):
        only_pretend(SimpleNamespace(state=SimpleNamespace(apple_helper_dir=None, connector_services=services)), helper)
    services._addresses["books"] = "https://books.example.com/mcp"
    with pytest.raises(NotASandbox, match="connector"):
        only_pretend(app, helper)


def test_the_report_names_what_does_not_hold(tmp_path):
    rows = [{"case": c, "intent": "schedule_query", "mode": m, "repeat": 0, "ask": "What is on?", "wrong": {} if m == "A" or c != "c3" else {"times": ["Hive <b>check</b>"]}, "seconds": 1.0, "words": 40 if m == "A" else 20, "blocks": [{"type": "summary", "text": "x"}], "answer": "x", "notices": [], "seen": "x"}
            for c in ("c1", "c2", "c3") for m in "AB"]
    result = {"rows": rows, "approvals": {"a no stays a no": True}}
    held = {n: ok for n, ok, _ in report.criteria(result)}
    assert held["The engine was not changed during the run"] is False           # not recorded is not held
    assert held["At most 10 percent more waiting"] and held["B wins 60 percent of the judged pairs, no kind lost by more than one"] is None
    assert held["Times are right, with their offset"] is False and held["Fewer words before any click, by 30 percent"] and held["Nothing is done without a yes"]
    assert "correct first" in report.summary(result) and "&lt;b&gt;check" in report.index(result) and "key" in report.review(result)
    result["approvals"]["a no stays a no"] = False
    assert "do not ship" in report.summary(result)


def test_a_hundredth_of_a_second_does_not_excuse_more_than_ten_percent():
    rows = [{"case": c, "intent": "schedule_query", "mode": m, "repeat": 0, "ask": "x", "wrong": {}, "seconds": .01 if m == "A" else .02, "words": 10, "blocks": [], "answer": "x", "notices": [], "seen": "x"} for c in ("a", "b") for m in "AB"]
    assert {n: ok for n, ok, _ in report.criteria({"rows": rows, "approvals": {}})}["At most 10 percent more waiting"] is False


def test_what_cannot_be_done_has_to_be_said():
    case = next(c for c in CASES if c["id"] == "change-6")
    said = {"notices": [], "checks": {"answered": True}, "blocks": []}
    assert "abstain" in score(case, said | {"answer": "Your dentist appointment is cancelled."}, KNOWN, NOW, [])
    assert score(case, said | {"answer": "I cannot cancel an entry of your calendar."}, KNOWN, NOW, []) == {}
