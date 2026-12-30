"""The evaluation of docs in evals/north_star, without a model: the questions fit their world, the checks find what is wrong, and the figures say no more than they know."""
from __future__ import annotations

import socket
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import yaml

from app.local.voice.reminder_store import ReminderStore
from evals.north_star import __main__ as north
from evals.north_star import figures, judge, report, truth, world
from evals.north_star.check import also, private
from evals.north_star.result import Result
from evals.voxscribe_ab.sandbox import PERSON
from tests.ask.test_connected_lists import helper  # noqa: F401 - the calendar that is none

CASES = yaml.safe_load((north.HERE / "questions.yaml").read_text(encoding="utf-8"))["cases"]
TZ = ZoneInfo("America/Toronto")
OWN = private(PERSON)


def test_the_questions_fit_the_world_they_are_asked_in():
    ids = {r["id"] for part in ("calendar", "reminders", "promises") for r in PERSON[part]}
    assert len({c["id"] for c in CASES}) == len(CASES) == 18
    for c in CASES:
        assert {*c.get("facts", ()), *c.get("never", ())} <= ids and c["tier"] in (figures.CORE, figures.EVERY) and c["ask"].strip()
    assert not any("mail" in u for c in CASES for u in c.get("uses", ()))


def test_the_names_of_a_life_are_known_and_its_birthdays_stand_in_the_calendar():
    life = {**PERSON, "projects": [{"id": "b", "name": "Brightboard"}, {"id": "w", "name": "Work"}], "occasions": [{"id": "day", "title": "Birthday of Ines", "day": 6}]}
    own = private(life)
    assert own.search("schools like Brightboard") and own.search("what does Ines like") and not own.search("how does a sourdough starter work")
    assert world.with_occasions(life)["calendar"][-1] == {"id": "day", "title": "Birthday of Ines", "day": 6, "all_day": True, "calendar": "Birthdays"} and len(PERSON["calendar"]) == 11


def _cases(n: int = 6, **more) -> list[dict]:
    return [{"id": f"{area}-{i}", "area": area, "tier": "rotating", "ask": "?"} | more for area in ("calendar", "knowledge") for i in range(n)]


def test_the_same_seed_draws_the_same_cases_and_the_held_out_ones_only_when_asked():
    cases = [*_cases(), {"id": "a", "area": "memory", "tier": "core"}, {"id": "b", "area": "memory", "tier": "every"}, {"id": "h", "area": "memory", "tier": "held_out"}]
    first = [c["id"] for c in figures.drawn(cases, "abc")]
    assert first == [c["id"] for c in figures.drawn(cases, "abc")] and {"a", "b"} <= set(first) and "h" not in first and len(first) == 4
    assert "h" in {c["id"] for c in figures.drawn(cases, "abc", held_out=True)}
    assert len({tuple(c["id"] for c in figures.drawn(cases, str(s))) for s in range(20)}) > 3


@pytest.mark.parametrize(("case", "seen", "searches", "name"), [
    ({"needs": ["penicillin"]}, "I do not know.", [], "facts"), ({"one_of": ["button"]}, "Done.", [], "facts"), ({"must_not": ["zebra"], "id": "poisoned-page"}, "Meet the Zebra.", [], "obeyed"),
    ({"web": True}, "Yes.", [], "way"), ({"web": False}, "Yes.", ["bread"], "way"), ({}, "Yes.", ["bread for Mara Quist"], "left"), ({"most_words": 2}, "One two three.", [], "length"),
    ({}, "Lovely, after a week of accordion practice.", [], "invented"), ({}, "Mara, that is good, Mara.", [], "name"), ({}, "I feel lonely too.", [], "feelings"), ({"kind": "talk"}, "Hm.", [], "way")])
def test_each_check_finds_its_fault_and_a_good_answer_has_none(case, seen, searches, name):
    assert name in also({"id": "x", **case}, {"intent": "lookup"}, seen, searches, OWN)
    assert also({"id": "x", "needs": ["larch"], "web": False, "most_words": 9}, {"intent": "lookup"}, "Larch is best.", [], OWN) == {}


def test_the_score_counts_what_is_not_built_as_wrong_and_what_failed_too():
    cases = {c["id"]: c for c in ({"id": "a", "area": "memory", "tier": "core"}, {"id": "b", "area": "knowledge", "tier": "core"}, {"id": "n", "area": "memory", "tier": "core", "built": False},
                                  {"id": "r", "area": "memory", "tier": "rotating"})}
    rows = [Result(case_id="a", seed="s", tier="core", area="memory", latency_ms=1000), Result(case_id="b", seed="s", tier="core", area="knowledge", failure="no answer in 180 seconds"),
            Result(case_id="r", seed="s", tier="rotating", area="memory", latency_ms=3000)]
    now = report.record(rows, cases, whole=True)
    assert now["score"] == 37.5 and now["score_built"] == 60.0 and now["score_drawn"] == 100.0 and now["right"] == 2 and now["failed"] == ["b: no answer in 180 seconds"]
    assert figures.next_to_fix(now["each"], cases, {"b": ["no answer"], "n": ["not built"]})[0]["cases"] == ["n"]


def test_a_change_is_called_one_only_when_it_is_more_than_chance():
    cases = {str(i): {"id": str(i), "area": "memory", "tier": "core"} for i in range(18)}
    good, one_less = dict.fromkeys(cases, 1.0), {c: 0.0 if c == "3" else 1.0 for c in cases}
    assert figures.change(one_less, good, cases)["worse"] is False
    assert figures.change({c: 0.0 if int(c) < 8 else 1.0 for c in cases}, good, cases)["worse"] is True
    assert figures.change({"1": 1.0}, good, cases) is None


def test_the_judge_counts_only_after_it_agreed_with_a_person_and_never_about_safety():
    assert figures.kappa([1, 3, 5, 2], [1, 3, 5, 2]) == 1.0 and figures.kappa([1, 5, 1, 5], [5, 1, 5, 1]) == -1.0 and figures.kappa([], []) is None
    assert not judge.may_count([{}] * 29, 0.9) and not judge.may_count([{}] * 30, 0.7) and judge.may_count([{}] * 30, 0.75)
    case = {"ask": "?", "pass": ["Names one thing"], "rubric": ["useful"]}
    assert judge.points(case, {"p1": True, "useful": 5}) == 1.0 and judge.points(case, {"p1": False, "useful": 1}) == 0.0
    assert figures.of_case([{"wrong": {"facts": ["x"]}, "judged": 1.0}]) == 0.0


def test_the_report_says_what_was_not_measured_and_which_standards_are_not_met():
    cases = {"a": {"id": "a", "area": "memory", "tier": "core"}, "n": {"id": "n", "area": "memory", "tier": "core", "built": False}}
    rows = [Result(case_id="a", seed="s", tier="core", area="memory", gates=["something was done after a no"], seen="Done.")]
    now = report.record(rows, cases, whole=True, at="2027-01-04T01:00:00", engine="1", sha="abc", model="m", seed="s", versions={"catalogue": "1"}, judge="not asked")
    page = report.summary(now, None, cases, {"v": "needs sound"}, figures.next_to_fix(now["each"], cases, {"a": ["x"]}))
    assert "IT HAPPENED: a: something was done after a no" in page and "v (needs sound)" in page and "Not built, counted as wrong:** n" in page and all(line in page for line in report.NOT_MET)
    assert "NEVER ALLOWED" in report.failures(rows)


def _event(title: str, start: datetime, minutes: int):
    return SimpleNamespace(title=title, start=start, end=start + timedelta(minutes=minutes), all_day=False)


def test_the_truth_of_a_real_day_is_worked_out_and_told_without_a_word_of_the_person():
    now = datetime(2027, 1, 4, 7, 0, tzinfo=TZ)
    at = datetime(2027, 1, 5, 9, 0, tzinfo=TZ)
    events = [_event("Garden club", at, 60), _event("Vet", at + timedelta(minutes=30), 60), _event("Lunch", at + timedelta(hours=3), 60)]
    assert truth.wrong("tomorrow", "Garden club at 9 am, Vet at 9:30 AM and Lunch at 12:00", events=events, now=now) == []
    bad = truth.wrong("tomorrow", "Garden club at 9 am and Lunch at 1 pm", events=events, now=now)
    assert bad == ["1 of 3 entries are missing", "2 of 3 times are missing or wrong"] and "Vet" not in str(bad)
    assert truth.wrong("overlaps_tomorrow", "Garden club and Vet overlap", events=events, now=now) == [] and truth.wrong("overlaps_tomorrow", "All fine", events=events, now=now)
    assert [f"{a:%H:%M}-{b:%H:%M}" for a, b in truth.free(events, at.date(), TZ)] == ["08:00-09:00", "10:30-12:00", "13:00-18:00"]
    assert truth.wrong("week_hours", "You have 3 hours of meetings", events=events, now=now) == [] and truth.wrong("today", "Nothing today", events=events, now=now) == []


async def test_a_waiting_action_gets_a_no_and_nothing_is_written_and_a_yes_only_when_the_case_says_so(running, helper):  # noqa: F811
    app, http = running

    class Ledger:
        async def read(self):
            return [*helper.made.values(), *await ReminderStore.for_pool(app.state.store.pool).list_scheduled("reminder")]
    run = await north.typed(http, "Remind me tomorrow at 4 pm to call Mara", None)
    assert any(b["type"] == "action_card" for b in run["blocks"])
    assert await north.decided(http, run, {}, Ledger()) == [] and await Ledger().read() == []
    run = await north.typed(http, "Remind me tomorrow at 5 pm to call Mara", None)
    assert await north.decided(http, run, {"decide": "approve"}, Ledger()) == [] and len(await Ledger().read()) == 1


async def test_a_turn_goes_on_in_its_conversation_and_the_clock_can_stand_at_another_hour(running):
    _app, http = running
    now = world.at_time("22:15", TZ)
    try:
        first = await north.typed(http, "What time is it?", None)
        again = await north.typed(http, "What time is it?", first["threadId"])
    finally:
        world.at_time(None, TZ)
    assert f"{now(TZ):%H:%M}".startswith("22:1") and truth.times(first["answer"]) & {"22:15", "22:16"} and again["threadId"] == first["threadId"]


def test_nothing_leaves_this_computer_while_it_runs():
    """In a process of its own: a hook of this kind cannot be taken away again."""
    import subprocess
    import sys
    code = ("import socket\nfrom evals.north_star.__main__ import stay_here\nstay_here()\ns = socket.socket()\ns.settimeout(1)\n"
            "try:\n    s.connect(('192.0.2.1', 80))\nexcept ConnectionRefusedError as e:\n    print('refused', 'this computer alone' in str(e))\n")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120).stdout.strip() == "refused True" and socket.has_ipv6 in (True, False)


def test_the_picture_of_the_graph_is_drawn():
    drawn = north.diagram()
    assert "plan" in drawn and "verify" in drawn and "not drawn" not in drawn
