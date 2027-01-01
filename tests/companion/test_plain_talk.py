"""How a long talk stays plain: what is said twice is said as such, no question of a help desk, and no line that answers nothing. Invented lines; no model."""
from types import SimpleNamespace

import pytest

from app.local import companion
from app.local.companion import guard
from app.local.config import Config
from app.local.turns import one


@pytest.fixture(autouse=True)
def _new_session():
    companion.clear()
    yield
    companion.clear()


def _plan(text: str, **more) -> companion.Plan:
    return companion.plan(SimpleNamespace(state=SimpleNamespace(settings=None)), text, **more)


def test_a_sentence_that_was_said_before_is_said_as_such():
    first = "Patience is its own reward, built on mornings and not on maps."
    assert guard.tidy(f"Yes. {first}", _plan("Is patience worth it, honestly?", aloud=True)).endswith(first)
    assert guard.tidy(f"I think {first[0].lower()}{first[1:]}", _plan("What do you believe?", aloud=True)).startswith("As I said, I think patience is its own reward")
    assert not guard.tidy("Lighthouses need two keepers.", _plan("What do you believe about love?", aloud=True)).startswith("As I said")


def test_no_question_of_a_help_desk_when_there_is_an_answer():
    plan = _plan("Should neighbours share one garden, what do you think?", aloud=True)
    assert guard.tidy("Yes, with two sets of tools. Would you like to see how it works?", plan) == "Yes, with two sets of tools."


def test_what_speaks_of_them_is_still_better_than_a_line_that_answers_nothing():
    plan = _plan("Ha, you clown, would you let him sail your boat?", name="Mara", aloud=True)
    said = guard.tidy("Mara's rule is that nobody sails before breakfast.", plan)
    assert said == "Mara's rule is that nobody sails before breakfast."


def test_their_name_takes_no_place_among_the_worn_words(monkeypatch):
    said = [{"role": "assistant", "content": f"Mara, the lantern again, {n}."} for n in ("one", "two", "three")]
    monkeypatch.setattr(one, "current_session", lambda: SimpleNamespace(history=said))
    assert "lantern" in one.worn("Go on.", "Mara") and "mara" not in one.worn("Go on.", "Mara")


def test_how_much_of_the_voice_stays_in_memory_is_a_setting(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VOXSCRIBE_CARAMEL_WIRED_GB", raising=False)
    assert Config().caramel_wired_gb == 0.0


@pytest.mark.parametrize("asked,said,claims", [
    ("Fair. Change of topic. Arranged marriage or love marriage?", "But arranged unions can offer a strong, tested foundation if both choose each other freely.", False),
    ("Fair. Change of topic. Arranged marriage or love marriage?", "Love marriage is a wild dance, but arranged is like a well-tuned engine.", False),
    ("Arranged marriage or love marriage, which one is better?", "Arranged marriages rely on families, and arranged is not worse.", False),
    ("Arrange a lunch with Bo", "I arranged the lunch with Bo.", True), ("Arrange a lunch with Bo", "Lunch arranged.", True),
])
def test_a_kind_of_marriage_is_nothing_that_was_arranged(asked, said, claims):
    from app.local.ask import deeds
    assert bool(deeds.claimed(said, asked)) is claims
