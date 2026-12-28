"""Recordings: what was said, and their notes and summaries. A conversation with the assistant is not one of them."""
from app.local.ask import own
from app.local.ask.tools.base import Call, Found, Look, Tool, passage

AROUND_MS = 30_000              # what is said just before and after belongs to the answer
_NOT_ASSISTANT = "m.origin <> 'wake'"
_HERE = "(%(project)s::text IS NULL OR m.project_id = %(project)s)"

_WRITTEN = f"""
    SELECT * FROM (
        SELECT m.id, m.title, m.started_at, 'Summary' AS part,
               concat_ws(E'\\n', s.overview, (SELECT string_agg(concat_ws(': ', d->>'title', d->>'body'), E'\\n')
                                             FROM jsonb_array_elements(coalesce(s.details, '[]'::jsonb)) d)) AS body
        FROM meetings m JOIN summaries s ON s.meeting_id = m.id WHERE {_NOT_ASSISTANT} AND s.status = 'ready' AND {_HERE}
        UNION ALL
        SELECT m.id, m.title, m.started_at, 'Notes', string_agg(n.text, E'\\n' ORDER BY n.offset_ms)
        FROM meetings m JOIN notes_blocks n ON n.meeting_id = m.id WHERE {_NOT_ASSISTANT} AND {_HERE} GROUP BY m.id
    ) w, websearch_to_tsquery('english', %(words)s) q
    WHERE to_tsvector('english', w.title || ' ' || w.body) @@ q
    ORDER BY ts_rank_cd(to_tsvector('english', w.title || ' ' || w.body), q) DESC, w.started_at DESC NULLS LAST LIMIT %(most)s"""

_SAID = f"""
    SELECT s.id, s.meeting_id, m.title, m.started_at, s.start_ms
    FROM transcript_segments s JOIN meetings m ON m.id = s.meeting_id, websearch_to_tsquery('english', %(words)s) q
    WHERE {_NOT_ASSISTANT} AND {_HERE} AND to_tsvector('english', s.text) @@ q
    ORDER BY ts_rank_cd(to_tsvector('english', s.text), q) DESC, m.started_at DESC NULLS LAST, s.start_ms LIMIT 40"""

_NEAR = """
    SELECT start_ms, speaker, text FROM transcript_segments
    WHERE meeting_id = %s AND start_ms BETWEEN %s AND %s ORDER BY start_ms, source, id"""


async def run(c: Call, look: Look) -> Found:
    query = c.query or look.question
    words = own.any_word(query)
    found = []
    for meeting, title, at, part, body, *_ in await own.rows(look, _WRITTEN, {"words": words, "most": 4, "project": look.inside}):
        text = own.window(body or "", query)
        if text and own.fits(query, f"{title} {text}"):
            found.append(passage("recording", TOOL.source, meeting, title, f"Recorded {own.day(at)}\n{text}" if at else text,
                                 section=part, meetingId=meeting))
    written = found[:max(1, look.limit // 2)]
    said, taken = [], []
    for segment, meeting, title, _at, start in await own.rows(look, _SAID, {"words": words, "project": look.inside}):
        if len(said) >= look.limit or any(m == meeting and abs(start - s) <= 2 * AROUND_MS for m, s in taken):
            continue
        near = await own.rows(look, _NEAR, (meeting, start - AROUND_MS, start + AROUND_MS))
        text = own.window("\n".join(f"[{own.clock(ms)}] {f'{who}: ' if who else ''}{line.strip()}" for ms, who, line in near), query)
        if own.fits(query, f"{title} {text}"):
            taken.append((meeting, start))
            said.append(passage("recording", TOOL.source, meeting, title, text, section="Transcript", locator=own.clock(start),
                                meetingId=meeting, segmentId=segment, startMs=start))
    # What was said comes first: a summary is somebody's reading of it. Each keeps some room.
    most = look.limit - min(len(written), max(1, look.limit // 3))
    found = (said[:most] + written + said[most:])[:look.limit]
    return found, f"{len(found)} places in recordings"


TOOL = Tool("search_recordings", "find what was said in the person's recordings and meetings, with their notes and summaries", run,
            "recordings", "Searching your recordings")
