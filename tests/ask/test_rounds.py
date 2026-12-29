"""A person who works in rounds of two weeks gets the work split along them (VOX-GOL-002, VOX-WRK). Invented person."""
from __future__ import annotations

from app.local.ask import aims, offer
from app.local.ask.survey import Source, Survey
from tests.ask.test_goals import Script

WEB = Survey((Source("web_search", "Web search", "ready"),))


async def test_two_weeks_are_split_by_code_and_ideas_come_first():
    said = "I am Mara, I kept bees for 14 years and want to ship a product every two weeks. How can you help me?"
    made = await offer.make(Script(), WEB, said, "", "", False, lambda _w: None, lambda _t: True)
    assert "Days 1 to 2, research." in made.text and "Days 13 to 14, launch." in made.text and made.card["options"][0]["act"] == {"kind": aims.WORK, "ask": offer.FIRST_IDEAS}
    other = await offer.make(Script(), WEB, "I want to learn to swim in two weeks. How can you help me?", "", "", False, lambda _w: None, lambda _t: True)
    assert "Days 1 to 2" not in other.text
