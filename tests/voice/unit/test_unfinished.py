"""What the recognizer writes for half a sentence is held, and a whole one is not (VOX-TRN-002)."""
from __future__ import annotations

import pytest
from voxscribe.silence_policy import assess_completeness

from app.local.voice.unfinished import as_judged


@pytest.mark.parametrize("text", [
    # as small.en wrote them, on synthetic voices
    "Can you tell me?", "I was wondering.", "I think.", "Set a timer for", "I would like to.", "What's the...", "Um, I think.",
    "Do you know?", "Tell me about the...", "Could you please?",
    "Hey Vox, can you tell me?", "Remind me to.", "Let me remember...", "I want you to", "How do I?", "Actually, I was going to ask."])
def test_half_a_sentence_is_not_finished(text):
    assert not assess_completeness(as_judged(text)).complete


@pytest.mark.parametrize("text", [
    "Can you help me?", "Can you hear me?", "What time is it?", "Why?", "What?", "Yes.", "No, thanks.", "What are you looking for?",
    "Tell me about the sea.", "I was wondering if I have anything tomorrow.", "Can you tell me how bread rises?", "What is the weather?",
    "Remind me to call Theo at five.", "How are you?", "Who wrote it?", "Never mind.", "I think so.", "Set a timer for ten minutes.",
    "Is it on?", "What is that?", "That's all."])
def test_a_whole_one_ends_as_before(text):
    assert as_judged(text) == text and assess_completeness(as_judged(text)).complete
