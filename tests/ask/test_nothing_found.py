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
