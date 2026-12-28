""""Remind me what ..." is talk, "add a reminder ..." is a task (VOX-TLS-006 item 11)."""
from __future__ import annotations

import pytest

from app.local.voice.remind_me import told


@pytest.mark.parametrize(("said", "asked"), [
    ("remind me what's on tomorrow", "what's on tomorrow"),
    ("Hey Vox, can you remind me who wrote Hamlet?", "who wrote Hamlet"),
    ("remind me when my next meeting is", "when is my next meeting"),
    ("remind me where the spare key is", "where is the spare key"),
    ("remind me what I told you about Ana", "what did I tell you about Ana"),
    ("remind me what Sarah said", "what did I tell you about Sarah"),
    ("remind me about the dentist", "what did I tell you about the dentist"),
    ("remind me about the dentist tomorrow", "what's on my calendar tomorrow"),
    ("can you remind me of the plan for Friday, please", "what's on my calendar Friday"),
    ("remind me of my tasks for today", "what's in Things today"),
    ("remind me what I planned to do tomorrow", "what's in Things tomorrow"),
    ("remind me what I promised", "what did I promise"),
])
def test_a_question_is_asked_as_one(said, asked):
    assert told(said) == asked


@pytest.mark.parametrize("said", [
    "add a reminder to call Sam", "set a reminder for five", "create a reminder about the rent on Friday at nine",
    "remind me", "remind me to call Sam", "remind me at five to call Sam", "remind me tomorrow to pay the rent", "remind me in ten minutes",
    "remind me about the oven in ten minutes", "remind me about the dentist tomorrow at three", "remind me on Friday to call Sam",
    "remind me that I have a call at four", "remind me about the rent every Friday", "remind me about the plants to water",
    "don't remind me tomorrow", "what reminders do I have", "she will remind me what to buy", ""])
def test_a_task_stays_a_task(said):
    assert told(said) is None
