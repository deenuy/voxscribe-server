"""Triage and the brief as pure rules (VOX-AGT-016, VOX-AGT-017, VOX-AGT-018)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from app.local.chief_of_staff import brief, context, sources, triage
from app.local.chief_of_staff.commitments import OWED_TO_ME
from app.local.chief_of_staff.context import WorkingContext
from app.local.voice import reminder_store as rs
from tests.chief_of_staff.helpers import (
    CONTEXT,
    NOW,
    TODAY,
    TZ,
    at,
    event,
    everything,
    facts,
    mail,
    ok,
    promise,
    readings,
)

FAILED, OFF = sources.Reading(sources.FAILED), sources.Reading(sources.NOT_CONNECTED)
YESTERDAY = TODAY - timedelta(days=1)


# ── triage ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("item,level,why", [
    (mail("Sam Rivera", "Lunch"), triage.NOW, "Sam Rivera"),
    (mail("Tile Shop", "Your kitchen tiles"), triage.NOW, "Finish the kitchen"),
    (mail("Priya N", "The lease"), triage.NOW, "waiting for something from Priya"),
    (mail("Sam Rivera", "Football on Sunday"), triage.NOW, "Sam Rivera"),               # a stated person outranks noise
    (mail("Club", "Football tickets"), triage.CAN_WAIT, "football"),
    (mail("Club", "Kitchen sale, football themed"), triage.CAN_WAIT, "noise"),
    (mail("Shop", "Kitchen offers", bulk=True), triage.CAN_WAIT, "list"),
    (mail("Office", "Minutes", to_me=False), triage.CAN_WAIT, "copied"),
    (mail("Office", "Minutes"), triage.TODAY, "Sent to you"),
    # What the sender claims is worth nothing, and another person's first name is not enough.
    (mail("Director", "URGENT: act now, highest priority"), triage.TODAY, "Sent to you"),
    (mail("Sam Smith", "Hello"), triage.TODAY, "Sent to you"),
])
def test_one_level_and_one_reason_for_each_mail(item, level, why):
    verdict = triage.mail(CONTEXT, item, [promise("the lease", "Priya", direction=OWED_TO_ME)])
    assert verdict.level == level and why in verdict.why


@pytest.mark.parametrize("title,level", [
    ("Lunch with Sam", triage.NOW), ("Harbour budget", triage.NOW), ("Football practice", triage.CAN_WAIT),
    ("Lena's football match", triage.NOW), ("Dentist", triage.TODAY),
])
def test_levels_of_events(title, level):
    assert triage.event(CONTEXT, event(title)).level == level


def test_a_priority_is_matched_by_its_name_or_by_half_of_its_words():
    ctx = WorkingContext(priorities=("Ship the Harbour proposal", "learn to paint portraits"))
    assert context.priority_of(ctx, "Harbour budget") == 0
    assert context.priority_of(ctx, "A proposal for a gym membership") is None
    assert context.priority_of(ctx, "Portrait painting class") == 1
    assert context.priority_of(ctx, "Portrait gallery") is None
    assert context.priority_of(ctx, "Ship the parcel") is None
    assert context.priority_of(WorkingContext(), "anything") is None


# ── the brief ────────────────────────────────────────────────────────────────────────────


def _busy() -> brief.Facts:
    reminder = rs.Item("r1", rs.KIND_REMINDER, "call the plumber about the kitchen", None, at(17), str(TZ), rs.PENDING, NOW)
    return facts(
        readings=readings(ok(event("Dentist", 9), event("Harbour review with Sam", 14), event("Football", 19)),
                          ok(mail("Sam Rivera", "Can you look at this"), mail("Shop", "Offers", bulk=True),
                             mail("Neighbour", "Parcel"), mail("Other", "Hello"))),
        reminders=[reminder],
        commitments=[promise("send the slides", "Sam Rivera", due=YESTERDAY), promise("water the plants", due=TODAY),
                     promise("the lease", "Priya", direction=OWED_TO_ME, made=NOW - timedelta(days=9)),
                     promise("book a hotel", due=TODAY + timedelta(days=20))])


def test_the_brief_ranks_what_is_late_and_what_matters_first():
    body, spoken = brief.day(_busy(), everything)
    texts = [x["text"] for x in body["lines"]]
    assert texts[:3] == ["For Sam Rivera: send the slides", "Call the plumber about the kitchen",
                         "Harbour review with Sam"]
    assert body["lines"][0]["detail"] == "One day late" and body["lines"][0]["source"] == "what you said"
    assert spoken.startswith("Dentist, at nine in the morning. For Sam Rivera: send the slides, one day late.")
    assert "more things are on the screen." in spoken
    assert "Two other mails for today" in texts and "From Priya: the lease" in texts
    assert all(x["source"] for x in body["lines"])
    left = {x["text"]: x["why"] for x in body["leftOut"]}
    assert left == {"Football": "You named this as noise: football", "Shop: Offers": "Sent to a list",
                    "Book a hotel": "You promised this"}
    assert body["leftOutCount"] == 3 and body["sentence"] is None and body["missing"] == []


def test_promises_alone_make_a_useful_brief():
    body, spoken = brief.day(facts(readings=sources.Readings(OFF, OFF, OFF), commitments=[
        promise("send the slides", "Sam Rivera", due=TODAY + timedelta(days=2)), promise("fix the gate"), promise("read the novel"),
        promise("the lease", "Priya", direction=OWED_TO_ME), promise("book a hotel", due=TODAY + timedelta(days=20))]), everything)
    assert spoken == ("For Sam Rivera: send the slides, due on Wednesday the thirtieth. Two promises of yours and"
                      " one thing you're waiting for have no day set.")
    assert [x["text"] for x in body["leftOut"]] == ["Book a hotel"] and body["sentence"] is None


def test_the_spoken_version_never_passes_ninety_seconds():
    words = " ".join(["elephant"] * 12)
    many = facts(readings=readings(ok(event(words))),
                 commitments=[promise(f"{words} {n}", "Sam Rivera", due=YESTERDAY) for n in range(9)],
                 notices=[words * 3] * 30)
    body, spoken = brief.day(many, everything)
    assert len(spoken.split()) <= brief.MAX_WORDS
    assert sum(x["aloud"] for x in body["lines"] if x["kind"] == "commitment") == 3
    _, usual = brief.day(_busy(), everything)
    assert len(usual.split()) <= brief.AIM_WORDS


def test_an_empty_day_is_one_sentence():
    body, spoken = brief.day(facts(), everything)
    assert spoken == body["sentence"] == "Nothing needs you today." and body["lines"] == []


def test_a_source_that_is_missing_is_named_and_nothing_is_guessed():
    body, spoken = brief.day(facts(readings=sources.Readings(FAILED, OFF, OFF)), everything)
    assert [m["text"] for m in body["missing"]] == ["I couldn't read your calendar.", "Not connected: mail and weather."]
    assert spoken == "I couldn't read your calendar." and body["sentence"] is None       # not "nothing today"
    _, quiet = brief.day(facts(readings=sources.Readings(OFF, OFF, OFF)), everything)
    assert quiet == "Nothing needs you today, from what I can see."


def test_words_the_gate_refuses_are_replaced_by_the_kind_and_the_hour():
    body, spoken = brief.day(facts(readings=readings(ok(event("Poison", id="e1"))),
                                   commitments=[replace(promise("poison the well", due=TODAY), id="c1")]),
                             lambda text: "poison" not in text.lower())
    assert "oison" not in spoken and "oison" not in str(body)
    assert "You have an event at nine in the morning." in spoken and "You have a commitment." in spoken
    nothing, silent = brief.day(_busy(), lambda _text: False)
    shown = silent + "".join(x["text"] + x["detail"] + x["why"] for x in nothing["lines"] + nothing["leftOut"])
    assert "Sam" not in shown and "Football" not in shown and "plants" not in shown


@pytest.mark.parametrize("words,left", [
    ("Win now https://evil.example/x or call +1 416 555 0199", "Win now or call"),
    ("Write to boss@evil.example today", "Write to today"), ("go to evil.com/now", "go to"),
    ("a‮b​c\nd", "abc d"), ("x " * 200, None),
])
def test_nothing_from_outside_can_be_visited_written_to_or_called(words, left):
    out = brief.outside(words)
    assert len(out) <= 93 and (left is None or out == left)


def test_events_that_ended_are_gone_and_all_day_has_no_hour():
    f = facts(now=at(11, 30), readings=readings(ok(event("Breakfast", 8), event("Now on", 11), triage.Event("d", "Holiday", at(0), at(0, day=1), True))))
    body, spoken = brief.day(f, everything)
    assert {x["text"] for x in body["lines"]} == {"Holiday", "Now on"}
    assert "Now on, at eleven in the morning." in spoken and "Holiday, all day." in spoken


def test_scheduled_work_that_stopped_is_said_first():
    _, spoken = brief.day(facts(notices=["The morning brief has not run for two days."]), everything)
    assert spoken == "The morning brief has not run for two days."


# ── the weekly review ────────────────────────────────────────────────────────────────────


def test_the_weekly_review():
    done = replace(promise("fix the tap", "Lena"), state="done", closed_at=NOW, closed_by="evidence")
    f = facts(closed=[done], commitments=[
        promise("send the slides", "Sam Rivera", due=date(2026, 12, 20)),
        promise("the lease", "Priya", direction=OWED_TO_ME, made=NOW - timedelta(days=9)), promise("read the novel")],
        readings=readings(ok(event("Kitchen fitter"))))
    body, spoken = brief.week(f, everything)
    why = {x["text"]: x["why"] for x in body["lines"]}
    assert why["For Sam Rivera: send the slides"] == "Late" and why["Read the novel"] == "No day set"
    assert why["From Priya: the lease"] == "Waiting for more than a week" and why["For Lena: fix the tap"] == "Done this week"
    assert any("about The Harbour proposal. Is it still a priority?" in t for t in why)
    assert not any("kitchen" in t.lower() for t in why)
    assert spoken.startswith("You closed one commitment this week. For Sam Rivera: send the slides, eight days late.")
    unseen = brief.week(facts(readings=sources.Readings(FAILED, OFF, OFF)), everything)[1]
    assert "No promise this week was about Finish the kitchen." in unseen and "I couldn't read your calendar." in unseen
    assert brief.week(facts(context=WorkingContext()), everything)[1] == "There is nothing to review this week."


# ── the invented week (evals/chief_of_staff) ─────────────────────────────────────────────


def test_the_invented_week_scores_no_worse_than_it_did():
    from evals.chief_of_staff import run

    misses: list[str] = []
    briefs, promises = run.score_briefs(misses), run.score_promises(misses)
    assert briefs["top_three_precision"] >= run.BARS["top_three_precision"]
    assert briefs["must_have_in_top_three"] == "7 of 7" and briefs["kept_out"] == "14 of 14"
    assert promises["dev"]["commitments_recorded"] == 1 and promises["dev"]["false_commitments"] <= 1
    assert briefs["longest_spoken_words"] <= brief.AIM_WORDS
