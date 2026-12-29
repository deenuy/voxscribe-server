"""A letter that the AI does not finish says so in one sentence, and what was written stays (VOX-GOL-006)."""
from __future__ import annotations

from app.local.agents.models import ModelFailed
from app.local.ask import draft


class Model:
    offline = False

    def __init__(self, *words: str) -> None:
        self.words = words

    async def stream(self, _purpose, _task, *, timeout_s, **_):
        for word in self.words:
            yield word
        raise ModelFailed("timeout")


async def written(*words: str) -> tuple[str, str]:
    heard: list[str] = []
    return await draft.write(Model(*words), "Write a letter to the bee club", "", "", heard.append), "".join(heard)


async def test_nothing_written_says_what_to_do():
    text, heard = await written()
    assert text == heard == draft.NOTHING


async def test_what_was_written_stays_with_a_word_on_the_end():
    text, heard = await written("Dear club, ", "the hives")
    assert text == heard == f"Dear club, the hives\n\n{draft.CUT}"
