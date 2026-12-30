"""Earlier conversations with the assistant: what the person said in them.

What the assistant answered is not evidence. A mistake it made once would otherwise come back as a source.
"""
import re

from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage
from app.local.voice.calendar_words import plain

_SQL = """
    SELECT t.meeting_id, t.user_text, t.started_at::timestamptz FROM turns t, websearch_to_tsquery('english', %s) q
    WHERE coalesce(t.user_text, '') <> '' AND NOT t.left_out AND to_tsvector('english', t.user_text) @@ q
    ORDER BY ts_rank_cd(to_tsvector('english', t.user_text), q) DESC, t.started_at DESC LIMIT %s"""


# What a person asks, or asks for, states nothing. A recogniser writes no question mark, so the words have to say it.
_ASKS = re.compile(r"(?:(?:please|can|could|would|will|do|does|did|is|are|am|was|were|has|have|may|should|shall)\b|(?:what|when|where|which|who|whom|whose|why|how)\b"
                   r"|(?:tell|show|find|search|look|give|list|read|open|play|stop|set|remind|add|create|delete|remove|cancel|check|explain|summari[sz]e|repeat|go|say|let|help|walk|take|get|send|call|start|turn)\b)", re.I)
_OF_THEMSELVES = re.compile(r"\b(?:i|i'm|i've|i'll|my|mine|we|we're|our|us|me)\b", re.I)


def states(said: str) -> bool:
    said = plain(said)
    return not said.endswith("?") and _ASKS.match(said) is None and _OF_THEMSELVES.search(said) is not None


async def run(c: Call, look: Look) -> Found:
    query = c.query or look.question
    found = []
    for meeting, said, at in await own.rows(look, _SQL, (own.any_word(query), look.limit * 3)):
        if own.fits(query, said) and states(said):
            found.append(passage("conversation", TOOL.source, meeting, f"Conversation on {own.day(at)}", f"The person said: {own.window(said, query)}",
                                 meetingId=meeting))
    return found[:look.limit], f"{len(found[:look.limit])} things said to the assistant"


TOOL = Tool("search_conversations", "find what the person told the assistant in earlier conversations", run, "conversations", "Searching your conversations")
