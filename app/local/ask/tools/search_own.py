"""Everything VoxScribe keeps itself, in one look. It costs nothing, so code adds it to a plan that has none of it."""
from dataclasses import replace

from app.local.ask import own, rules
from app.local.ask.tools import (
    search_conversations,
    search_documents,
    search_ideas,
    search_recordings,
)
from app.local.ask.tools.base import Call, Found, Look, Tool

PARTS = (search_recordings.TOOL, search_documents.TOOL, search_ideas.TOOL, search_conversations.TOOL)


async def run(c: Call, look: Look) -> Found:
    """One after the other from each part, so that none of them takes all the room."""
    lists = [(await part.run(c, replace(look)))[0] for part in PARTS
             if (not look.only or part.source in look.only) and (part.name != search_conversations.TOOL.name or rules.personal(look.question))]
    lists = [sorted(one, key=lambda p: not own.own_words(c.query, p["text"])) for one in lists]     # what the part itself says comes first
    found = [p for n in range(look.limit) for one in lists for p in one[n:n + 1]][:look.limit]
    return found, f"{len(found)} places in what VoxScribe keeps"


TOOL = Tool("search_own", "search everything VoxScribe keeps itself: recordings, documents, ideas, projects and conversations. The default when it is not clear where the answer is",
            run, "own", "Looking through what you keep")
