"""What counts as an answer to a nudge that was said aloud (VOX-AGT-025 item 8). The sentences are invented. No engine, no database."""
import pytest

from app.local.nudges import store as s
from app.local.nudges.answers import worded


@pytest.mark.parametrize("said", ["Never.", "never again", "No, never for this kind", "Never remind me of meetings", "Stop telling me", "stop reminding me about these", "Don't tell me about this", "no more of these"])
def test_never(said):
    assert worded(said) == s.NEVER


@pytest.mark.parametrize("said", ["Later", "later please", "Not now, thanks", "Remind me later", "remind me about it later", "Maybe later today", "in a bit", "Let's do it later"])
def test_later(said):
    assert worded(said) == s.LATER


@pytest.mark.parametrize("said", ["Never mind", "oh never mind", "Okay, nevermind."])
def test_never_mind_is_no_never(said):
    assert worded(said) == s.DISMISS


@pytest.mark.parametrize("said", ["I've never been to the harbour", "What do I have later today?", "what do i have later today", "Remind me to call Bo later", "Is there a later train",
                                  "The boat never leaves before nine", "Put the milk away, we need it later", "yes", "no", "Can you stop reminding me", "I'm not yet done with the letter"])
def test_other_words_are_no_answer(said):
    assert worded(said) is None
