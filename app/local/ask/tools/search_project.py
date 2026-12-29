"""The project's own files, recordings and ideas, before anything else. Code puts it in front of every plan of a session."""
from dataclasses import replace

from app.local.ask.tools import search_documents, search_ideas, search_recordings
from app.local.ask.tools.base import Call, Found, Look, Tool

PARTS = (search_documents.TOOL, search_recordings.TOOL, search_ideas.TOOL)


async def run(c: Call, look: Look) -> Found:
    """One after the other from each part, so that none of them takes all the room."""
    lists = [(await part.run(c, replace(look, within=True)))[0] for part in PARTS]
    found = [p for n in range(look.limit) for one in lists for p in one[n:n + 1]][:look.limit]
    return found, f"{len(found)} places in this project"


TOOL = Tool("search_project", "search this project's own files, recordings and ideas. The first place to look", run, "project", "Looking through this project")
