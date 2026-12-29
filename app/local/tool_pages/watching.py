"""The page of the news watch: where it looks, how often, and what is watched now."""
from __future__ import annotations

from app.local import cards
from app.local.responsibilities import lines, sources
from app.local.responsibilities.store import Store
from app.local.tool_pages.contracts import Connection, Example, Now, Profile, Setting
from app.local.tools import watching as w
from app.local.voice.reminder_store import device_zone


async def _settings(app) -> list[Setting]:
    settings = app.state.settings
    return [Setting("Where it looks", sources.names(sources.usual(app)) or None, "VOXSCRIBE_WATCH_SOURCES", tuple(sources.BUILT_IN)),
            Setting("How often, unless you say otherwise", lines.how_often(settings.watch_every_s), "VOXSCRIBE_WATCH_EVERY_S")]


async def _now(app) -> list[Now]:
    live = await Store.for_app(app).live()
    items = [cards.ChecklistItem(title=lines.capital(lines.topic(x)), due=None, overdue=False, list=x.state) for x in live]
    shown = cards.Checklist(timeZone=device_zone(getattr(app.state, "settings", None)), items=items[:cards.MOST], more=len(items) > cards.MOST, toDo=False)
    return [Now("What Vox is looking out for", shown, "Nothing. Ask it to watch the news for something.")]


PROFILES = (
    Profile("news_watch", {w.WATCH_START: "Begin a watch", w.WATCH_STOP: "End or pause one", w.WATCH_CHANGE: "Change one", w.WATCH_LOOK: "Look at one source"},
            "Vox tells what is published, by whom and when. It gives no advice on buying or selling and never acts on the news.",
            (Example("What are you watching for me?", icon="list"), Example("Watch the news for the CEO of Example Robotics resigning", "ask", icon="web")),
            connection=lambda _app: Connection("http_api", "https", "News feeds", None, "The news sources it names", "nobody"),
            settings=_settings, now=_now, placeholder="Watch the news for..."),
)
