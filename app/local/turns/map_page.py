"""Words typed on the page of Google Maps (turns/about.py): a way, a saved place, and everything else is looked for near the person."""
from __future__ import annotations

from app.local import assembled, cards
from app.local.ask import nearby
from app.local.places import maps, where
from app.local.places.service import metres_of, on


async def answer(app, text: str, session: str | None = None) -> list[str] | None:
    """What is said, with the links as a card. None: Google Maps has nothing for these words."""
    found = await where.told(app, text, session)
    if found is None and on(app):
        asked = nearby.asks(text) or nearby.asks(f"{text.rstrip(' .?!')} near me")
        town = await assembled.place_of(app) or maps.HOME
        found = await maps.near(app, asked, town, metres_of(asked.within), spoken=False) if asked is not None else None
    if found is None:
        return None
    if found.block is not None:
        links = [link for p in found.block.items if (link := cards.link(maps.titled(p), p.url)) is not None]
        cards.show(cards.Links(items=links, answer=None, note=maps.NAME), app)
    return [where.spoken(found)]
