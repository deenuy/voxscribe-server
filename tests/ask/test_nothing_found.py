"""An answer that only tells what the passages do not have is no answer (VOX-GOL-004)."""
import pytest

from app.local.ask.claims import found_nothing


@pytest.mark.parametrize(("reply", "nothing"), [
    ("NOT_FOUND", True),
    ("The provided passages do not contain a plan for the hives. While Passage 1 describes scales, it has no plan. Passage 2 lists slides on honey.", True),
    ("According to the provided passages, the hive was weighed by hand [1].", False),
    ("Hives lose weight in winter [1]. A scale shows it early [2].", False),
    ("A passage through the hive wall lets warm air out [1]. Close it in October [2]. Open it again in March [2].", False),
    ("The book calls it a bee passage. It is 9 mm wide [1]. Wider ones are filled with wax [1]. Narrower ones are closed [2].", False)])
def test_talking_about_the_passages_is_no_answer(reply, nothing):
    assert found_nothing(reply) is nothing


def test_only_what_is_said_of_oneself_goes_along_with_later_work():
    from app.local.ask.web import said_in
    runs = [{"question": "I am a beekeeper with 14 years of hives behind me. Research three ideas for me.", "intent": "work", "workId": "w1"},
            {"question": "Change the requirements: a person has to approve every fix before it runs, and add Slack alerts", "intent": "work", "workId": "w1"},
            {"question": "I want to sell honey in the whole country, how can you help me?", "intent": "goal"}]
    told = said_in(runs)
    assert "14 years" in told and "sell honey" in told and "Slack" not in told and "Research three" not in told
