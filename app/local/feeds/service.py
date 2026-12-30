"""Starts and stops the feeds with the engine. Nothing with the switch off (VOXSCRIBE_FEEDS)."""
from __future__ import annotations

import logging

from app.local.ask import helper
from app.local.feeds import movies
from app.local.feeds.refresh import Refresher

log = logging.getLogger(__name__)


def start(app) -> None:
    if not getattr(app.state.settings, "feeds", False):
        return
    if movies.typed not in helper.BY_RULE:
        helper.BY_RULE.append(movies.typed)         # a typed question is answered from what is kept, like a spoken one
        helper.TO_WEB.append(movies.wants_web)      # and when nothing kept fits, the web is asked, not the person's own documents
    app.state.feeds = Refresher(app)
    log.info("feeds: started key=%s", "set" if getattr(app.state.settings, "tmdb_key", "") else "none")


async def stop(app) -> None:
    for job in list(getattr(app.state, "feed_jobs", ())):
        job.cancel()
