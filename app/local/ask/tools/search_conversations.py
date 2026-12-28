"""Earlier conversations with the assistant: what the person said in them.

What the assistant answered is not evidence. A mistake it made once would otherwise come back as a source.
"""
from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage

_SQL = """
    SELECT t.meeting_id, t.user_text, t.started_at::timestamptz FROM turns t, websearch_to_tsquery('english', %s) q
    WHERE coalesce(t.user_text, '') <> '' AND to_tsvector('english', t.user_text) @@ q
    ORDER BY ts_rank_cd(to_tsvector('english', t.user_text), q) DESC, t.started_at DESC LIMIT %s"""


async def run(c: Call, look: Look) -> Found:
    query = c.query or look.question
    found = []
    for meeting, said, at in await own.rows(look, _SQL, (own.any_word(query), look.limit * 3)):
        # A question the person asked once states nothing.
        if own.fits(query, said) and not said.rstrip().endswith("?"):
            found.append(passage("conversation", TOOL.source, meeting, f"Conversation on {own.day(at)}", f"The person said: {own.window(said, query)}",
                                 meetingId=meeting))
    return found[:look.limit], f"{len(found[:look.limit])} things said to the assistant"


TOOL = Tool("search_conversations", "find what the person told the assistant in earlier conversations", run, "conversations", "Searching your conversations")
