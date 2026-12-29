"""The first clause of an answer, before its sentence is whole: it takes nothing from the gate."""
from __future__ import annotations

import pytest
from voxscribe.profile.loader import load_profile

from app.local import gate
from app.local.voice import opening
from app.local.voice.adapters.gate_policy import load_policy
from app.local.voice.clause_splitter import split_into_clauses
from tests.testdb import TEST_DATABASE_URL

THINGS = ("reminder", "timer", "alarm", "meeting", "appointment", "calendar", "message", "to-do list", "inbox")
DOERS = ("I", "I've", "I have", "I just", "I went ahead and", "We", "Your", "Those have been", "The timer is", "They're now", "It is", "Noted as yours")
VERBS = ("set", "scheduled", "cancelled", "added", "sent", "marked", "booked", "saved")
ASIDES = (", as you asked me to,", ", with the usual sound for it,", "; as always,", ": right away,")
BEFORE = ("", "The day after tomorrow at nine, ", "Rain is likely in the afternoon, so ", "On the kitchen speaker tonight, ")


def claims() -> list[str]:
    """Sentences that say something was done, with a comma in every place."""
    found = [f"{b}{d} {v}{a} {o} {t}{e}" for b in BEFORE for d in DOERS for v in VERBS for a in ("", *ASIDES) for o in ("a", "your")
             for t in THINGS for e in (".", ", and it is all done now.")]
    return [*found, *(f"{b}{k}{e}" for b in BEFORE for k in gate.ACTION_CLAIM_KEYWORDS for e in (" for five.", ", for five o'clock."))]


def test_whatever_a_rule_finds_does_not_begin_in_the_clause_that_was_said():
    """Every place in which any rule finds something in the whole sentence lies behind the clause."""
    released = judged = 0
    for sentence in claims():
        text = gate._normalise(sentence)
        where = [m.start() for shape in (gate._ACTION_CLAIM_RE, gate._CLAIM_SHAPES_RE) for m in shape.finditer(text)
                 if not gate._claims_nothing(text, m)]
        judged += bool(where)
        clause = opening.first_clause(sentence)
        if clause is None or gate.find_action_claim(clause) is not None:        # the gate stops the clause itself
            continue
        released += 1
        assert all(at >= len(clause) - 1 for at in where), sentence
    assert judged > 1000 and released > 1000        # both happen, or this shows nothing


@pytest.mark.parametrize("text", [
    "I went ahead with it, as you", "As far as I know, it", "Oh, that is a lovely question, and", "Sure, rainbows form when light bends, and",
    "As an AI language model, there", "Rainbows [DELEGATE: weather, today", "Three words here, and", "No boundary in this one",
    "The film (from 1994, with"])
def test_what_is_not_let_out(text):
    assert opening.first_clause(text) is None


def test_the_clause_is_the_voices_own_and_the_rest_follows():
    whole = "Rainbows form when light bends, and it splits into colours, which you see as an arc."
    clause = opening.first_clause(whole[:34])
    rest = opening.rest_of(whole, clause)
    assert [clause, *split_into_clauses(rest)] == split_into_clauses(whole)
    assert opening.rest_of("Something else.", clause) is None


@pytest.mark.parametrize("mode, text, may", [
    ("default", "how do rainbows form", True), ("default", "what is the weather today", False),
    ("classroom", "how do rainbows form", False), ("seniorcare", "how do rainbows form", False)])
def test_only_the_personal_product_and_only_what_does_not_change(mode, text, may):
    from app.local.config import Config

    settings = Config(database_url=TEST_DATABASE_URL, providers="fake", voice_mode=mode)
    assert opening.allowed(load_policy(load_profile(None), settings), text) is may
