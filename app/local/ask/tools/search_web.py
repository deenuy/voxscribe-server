"""Pages of the web, opened and read (web.py). Never beside what the person keeps: a question is for the web or for that."""
from __future__ import annotations

from app.local.ask import web
from app.local.ask.tools.base import Call, Found, Look, Tool, passage, through_the_runtime
from app.local.tools import builtin, web_search


async def run(c: Call, look: Look) -> Found:
    words = web.clean(c.query or look.question, look.names)
    if not words:
        return [], "no words to search for"
    outcome = await through_the_runtime(look, builtin.WEB_SEARCH, {"query": words}, web_search.execute)
    rows = [(title, url, text) for title, url, text in outcome.items if url.startswith("http") and web.key_of(url) not in look.seen and not (look.routine and web.only_collects(title))]
    # A question of Ask reads the pages that fit it best, and gives shorter passages. A routine reads what it is given, as before.
    quick = look.routine is None
    rows = web.fit(rows, f"{words} {look.question}", web.PAGES_EACH) if quick else rows[:look.limit]
    pages = await web.read_all([url for _, url, _ in rows], quick=quick)
    found = []
    for (title, url, excerpt), page in zip(rows, pages, strict=True):
        parts = web.best(page, f"{words} {look.question}", size=web.QUICK_WINDOW if quick else web.WINDOW) or ([excerpt] if excerpt.strip() else [])
        found += [passage(web.KIND, web.SOURCE, web.key_of(url), title or web.site(url), text, section=web.site(url),
                          url=url, site=web.site(url), read=bool(page), seen=web.key_of(url)) for text in parts]
    return found, f"{len(rows)} pages, {sum(map(bool, pages))} read"


TOOL = Tool(web.TOOL, "pages of the web on the question", run, web.SOURCE, "Searching the web", (builtin.WEB_SEARCH,))
